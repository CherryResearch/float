"""Use durable graph names to find current, citable memory sources for local recall."""

import json
import math
import re
import sqlite3
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from app.services.memory_consolidation import MemoryConsolidation, eligible_source_value
from app.services.recall_ranking import memory_retrieval_value, recall_terms
from app.services.reviewed_recall import _eligible
from app.services.temporal_recall import source_states
from app.utils.graph_store import (
    BOUND_MEMORY_KEY_SQL,
    GRAPH_QUERY_MAX_RESPONSE_BYTES,
    memory_source_revision,
)
from app.utils.memory_store import SQLITE_EXTENSIONS
from app.utils.workspace_registry import load_workspace_state

_SEARCH_WORDS = frozenset(
    "about any can could find give has have know please recall search tell there where".split()
)


def _register_scoring(db, terms, query):
    question = " " + " ".join(re.findall(r"[^\W_]+", query.casefold())) + " "

    @lru_cache(maxsize=512)
    def words(text):
        return recall_terms(text or "") - _SEARCH_WORDS

    def matches_name(name):
        # Require the intact name: two names from different people cannot be
        # stitched together to produce a match on a third person.
        phrase = " ".join(re.findall(r"[^\W_]+", (name or "").casefold()))
        if not phrase or (" " + phrase + " ") not in question:
            return False
        tokens = words(name)
        return bool(tokens) and tokens <= terms

    class Relevance:
        def __init__(self):
            self.matched = set()
            self.strongest_name = 0

        def step(self, name, predicate):
            if name:
                names = words(name)
                self.matched.update(names)
                self.strongest_name = max(self.strongest_name, len(names))
            self.matched.update(terms & words(predicate))

        def finalize(self):
            score = len(self.matched) / len(terms)
            if self.strongest_name >= 2:
                # An exact multiword entity should survive a descriptive question
                # even when the remaining terms require reading its source.
                return 0.55 + 0.45 * score
            if score >= 0.5:
                return score
            return 0

    db.create_function("matches_name", 1, matches_name)
    db.create_function(
        "matches_predicate", 1, lambda predicate: terms <= words(predicate)
    )
    db.create_aggregate("graph_relevance", 2, Relevance)


_INDEXED_NODES = """
    json_each(?) q CROSS JOIN graph_nodes n INDEXED BY idx_graph_nodes_recall_name
    ON n.canonical_name COLLATE NOCASE>=q.value
      AND n.canonical_name COLLATE NOCASE<q.value||char(1114111)
"""


def _graph_metadata_visible(raw, profiles, now):
    # Claims, roles and endpoint nodes can all carry their own privacy fields.
    if not isinstance(raw, str) or len(raw) > 65536:
        return False
    try:
        fields = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return _graph_fields_visible(fields, profiles, now)


def _graph_fields_visible(fields, profiles, now, source_ref=""):
    if not isinstance(fields, dict):
        return False
    if fields.get("accepted_by_user") is False or (
        fields.get("origin") == "assistant_proposal"
        and fields.get("accepted_by_user") is not True
    ):
        return False
    if any(
        str(fields.get(k, "")).strip().lower() in {"secret", "protected", "private"}
        for k in ("privacy", "privacy_mode")
    ):
        return False
    if not eligible_source_value(fields, now):
        return False
    if fields.get("namespace") and not fields.get("source_sync_namespace"):
        fields["source_sync_namespace"] = fields["namespace"]
    return _eligible(source_ref, fields, profiles, require_indexed=False)


def _register_visibility(db, profiles, now):
    @lru_cache(maxsize=256)
    def metadata_visible(raw):
        return _graph_metadata_visible(raw, profiles, now)

    db.create_function("metadata_visible", 1, metadata_visible)


_VISIBLE_GRAPH_EVIDENCE = """
  length(CAST(c.metadata_json AS BLOB))<=65536 AND metadata_visible(c.metadata_json)
  AND EXISTS (SELECT 1 FROM graph_claim_roles r WHERE r.claim_id=c.claim_id)
  AND NOT EXISTS (
    SELECT 1 FROM graph_claim_roles r LEFT JOIN graph_nodes n ON n.node_id=r.node_id
    WHERE r.claim_id=c.claim_id AND (length(CAST(r.metadata_json AS BLOB))>65536
      OR NOT metadata_visible(r.metadata_json) OR (r.node_id IS NOT NULL AND
      (n.status IS NULL OR lower(trim(n.status))!='active' OR
       length(CAST(n.attributes_json AS BLOB))>65536 OR NOT metadata_visible(n.attributes_json)))))
"""


_MATCHES = """
WITH predicates AS MATERIALIZED (SELECT DISTINCT predicate FROM graph_claims),
hits AS (
    SELECT r.claim_id, n.canonical_name AS name
    FROM {nodes} CROSS JOIN graph_claim_roles r ON r.node_id=n.node_id
    WHERE lower(trim(n.status))='active' AND length(n.canonical_name) BETWEEN 1 AND 512
      AND matches_name(substr(n.canonical_name,1,512))
    UNION ALL
    SELECT pc.claim_id, NULL FROM predicates p CROSS JOIN graph_claims pc ON pc.predicate=p.predicate
    WHERE length(p.predicate) BETWEEN 1 AND 512 AND matches_predicate(substr(p.predicate,1,512))
)
SELECT c.claim_id,graph_relevance(h.name,substr(c.predicate,1,512)) AS relevance
FROM hits h CROSS JOIN graph_claims c ON c.claim_id=h.claim_id
WHERE lower(trim(c.status))='active' AND c.epistemic_status IN ('observed','asserted')
  AND (c.valid_from IS NULL OR c.valid_from<=?) AND (c.valid_to IS NULL OR c.valid_to>?)
  AND (c.source_kind='memory' OR instr(c.metadata_json,'"memory_source_ref"')>0)
  AND {visible_evidence}
GROUP BY c.claim_id HAVING relevance>0
ORDER BY relevance DESC,c.created_at DESC,c.claim_id
"""


def _source_link(row):
    try:
        meta = json.loads(row["metadata_json"])
    except (ValueError, RecursionError):
        return None
    if not isinstance(meta, dict):
        return None
    if "memory_source_ref" in meta:
        bound = meta["memory_source_ref"]
        if not isinstance(bound, dict) or not isinstance(bound.get("revision"), str):
            return None
        key, revision = bound.get("key"), bound["revision"]
        if not revision or (
            row["source_kind"] == "memory" and row["source_ref"] != key
        ):
            return None
    elif row["source_kind"] == "memory":
        key, revision = row["source_ref"], None
    else:
        return None
    if not isinstance(key, str) or not key or meta.get("memory_key", key) != key:
        return None
    return key, revision


def current_memory_claim_filter(db, key, now):
    """Restrict claim rows and all counts to this source in the open read snapshot."""
    if (
        source_states(db, [key]).get(key, "current") != "current"
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'"
        ).fetchone()
    ):
        return "0", []
    item = MemoryConsolidation._source(db, key, now)
    profiles = load_workspace_state()[0]
    if not item or not _eligible(key, item, profiles, require_indexed=False):
        return "0", []
    revision = memory_source_revision(item)
    if not revision:
        return "0", []
    _register_visibility(db, profiles, now)

    def matches_binding(kind, ref, raw):
        link = _source_link(
            {"source_kind": kind, "source_ref": ref, "metadata_json": raw}
        )
        # Some claims cite a file alongside their bound memory. Its path is
        # part of the returned claim and also follows the workspace rules.
        return (
            link == (key, revision)
            and _eligible(ref, item, profiles, require_indexed=False)
            and _graph_fields_visible(json.loads(raw), profiles, now, source_ref=ref)
        )

    def details_visible(raw, reference):
        # Directed queries return the role values themselves, including structured
        # literals that may carry their own privacy labels.
        if raw is None:
            return True
        if len(raw) > GRAPH_QUERY_MAX_RESPONSE_BYTES:
            return False
        try:
            pending = [json.loads(raw)]
        except (TypeError, ValueError, RecursionError):
            return False
        while pending:
            field = pending.pop()
            if isinstance(field, dict):
                if not _graph_fields_visible(
                    field, profiles, now, source_ref=reference
                ):
                    return False
                pending.extend(field.values())
            elif isinstance(field, list):
                pending.extend(field)
        return True

    db.create_function("matches_memory_binding", 3, matches_binding)
    db.create_function("details_visible", 2, details_visible)
    return (
        f"({BOUND_MEMORY_KEY_SQL})=? AND c.epistemic_status IN ('asserted','observed') "
        f"AND {_VISIBLE_GRAPH_EVIDENCE} AND matches_memory_binding(c.source_kind,c.source_ref,c.metadata_json) "
        "AND details_visible(c.metadata_json,c.source_ref) AND NOT EXISTS ("
        "SELECT 1 FROM graph_claim_roles r LEFT JOIN graph_nodes n ON n.node_id=r.node_id "
        "WHERE r.claim_id=c.claim_id AND (NOT details_visible(r.value_json,NULL) "
        "OR NOT details_visible(r.metadata_json,r.node_id) "
        "OR NOT details_visible(n.attributes_json,n.canonical_name)))",
        [key],
    )


def _legacy_binding_current(item, claim_created):
    # For legacy links a graph edit must never revive an old association after a
    # correction or key reuse. Compare the original claim creation timestamp.
    created = item.get("created_at")
    wording = item.get("wording_updated_at") or item.get("updated_at")
    return (
        all(
            type(stamp) in (float, int) and math.isfinite(stamp) and stamp > 0
            for stamp in (created, wording, claim_created)
        )
        and created <= wording <= claim_created
    )


def graph_hit_is_current(hit, item, *, require_indexed=False):
    """Recheck the live source before handing a discovery result to a model."""
    if not eligible_source_value(item, time.time()):
        return False
    if require_indexed and not (item.get("vectorize") or item.get("vectorized_at")):
        return False
    revision = hit.get("_memory_source_revision")
    return bool(revision) and revision == memory_source_revision(item)


def _source_excerpt(value):
    value = memory_retrieval_value(value)
    if value is None:
        return ""
    graph_fields = {"graph_claims", "graph_nodes", "graph_triples"}
    if isinstance(value, dict) and graph_fields.intersection(value):
        value = {key: val for key, val in value.items() if key not in graph_fields}
        if not value:
            return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text.strip()[:400]


def _ranked_source_links(db, ranked_claims, deadline):
    # Sort compact IDs once, then read just enough claims to fill the source limit.
    # Many claims about one note must not consume the slots for other notes.
    while batch := ranked_claims.fetchmany(32):
        if time.monotonic() >= deadline:
            raise TimeoutError("Graph recall read budget exhausted")
        ids = [row["claim_id"] for row in batch]
        markers = ",".join("?" for _ in ids)
        bindings = {}
        for row in db.execute(
            "SELECT claim_id,source_kind,source_ref,metadata_json,created_at "
            f"FROM graph_claims WHERE claim_id IN ({markers})",
            ids,
        ):
            link = _source_link(row)
            if link:
                bindings[row["claim_id"]] = (*link, row["created_at"])
        states = source_states(db, (key for key, _, _ in bindings.values()))
        for row in batch:
            link = bindings.get(row["claim_id"])
            if link:
                key, revision, created_at = link
                if states.get(key, "current") == "current":
                    yield key, revision, created_at, row["relevance"]


def graph_memory_matches(
    path, query, *, workspace_profiles=None, require_indexed=False, limit=6
):
    """Return current source excerpts. The caller establishes an owner-local destination."""
    if (
        not path
        or Path(path).suffix.lower() not in SQLITE_EXTENSIONS
        or not isinstance(query, str)
    ):
        return []
    terms = recall_terms(query[:512]) - _SEARCH_WORDS
    if not terms or len(terms) > 32 or limit < 1:
        return []
    profiles = (
        workspace_profiles
        if workspace_profiles is not None
        else load_workspace_state()[0]
    )
    now = time.time()
    try:
        with closing(
            sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05
            )
        ) as db:
            deadline = time.monotonic() + 0.2
            db.set_progress_handler(lambda: time.monotonic() >= deadline, 500)
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            _register_scoring(db, terms, query[:512])

            _register_visibility(db, profiles, now)
            indexed = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_graph_nodes_recall_name'"
            ).fetchone()
            params = [now, now]
            if indexed:
                # Seek the first word of each potential entity in the query,
                # then validate the entire name before accepting its claim.
                # NOCASE folds ASCII; include non-ASCII letter forms explicitly.
                prefixes = set()
                for word in re.findall(r"[^\W_]+", query[:512]):
                    prefixes.add(word.lower())
                    if not word.isascii():
                        prefixes.update(
                            (word, word.upper(), word.title(), word.casefold())
                        )
                params.insert(0, json.dumps(sorted(prefixes), ensure_ascii=False))
            sql = _MATCHES.format(
                nodes=_INDEXED_NODES if indexed else "graph_nodes n",
                visible_evidence=_VISIBLE_GRAPH_EVIDENCE,
            )

            @lru_cache(maxsize=16)
            def current_source(key):
                item = MemoryConsolidation._source(db, key, now)
                if item and _eligible(key, item, profiles, require_indexed):
                    return item, memory_source_revision(item)
                return None, None

            results = {}
            for key, revision, created_at, relevance in _ranked_source_links(
                db, db.execute(sql, params), deadline
            ):
                if key in results:
                    continue
                item, current_revision = current_source(key)
                if not current_revision:
                    continue
                if revision is None:
                    if not _legacy_binding_current(item, created_at):
                        continue
                elif revision != current_revision:
                    continue
                text = _source_excerpt(item.get("value"))
                if not text:
                    continue
                results[key] = {
                    "_memory_source_revision": current_revision,
                    "id": item.get("rag_doc_id") or None,
                    "text": text,
                    "score": relevance,
                    "metadata": {
                        "source": "memory:" + key,
                        "memory_key": key,
                        "retrieved_via": "graph",
                    },
                }
                if len(results) >= min(limit, 12):
                    break
            return list(results.values()) if time.monotonic() < deadline else []
    except (OSError, ValueError, OverflowError, sqlite3.Error, RecursionError):
        # Missing, unavailable or oversized graphs leave ordinary retrieval usable.
        return []
