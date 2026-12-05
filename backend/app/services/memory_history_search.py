"""Deliberate literal search of reviewed past observations and device-local wording."""

import hashlib
import json
import sqlite3
import time
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.services import memory_temporal_store
from app.services.memory_consolidation import (
    MemoryConsolidation,
    _read_source,
    _temporal_version,
)
from app.utils.memory_versions import _cipher, retention_days
from app.utils.workspace_registry import (
    load_workspace_state,
    workspace_item_exclusion_reason,
)
from cryptography.fernet import InvalidToken

# Limit inspected records, even on a no-match page. The cursor advances past
# inspected nonmatches without storing plaintext or a derived search index.
SCAN_BUDGET = 64
CHAIN_BUDGET = 96
MAX_SQLITE_ID = 2**63 - 1


def _text(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _binding(term, key):
    return hashlib.sha256(
        json.dumps([term, key], ensure_ascii=False).encode()
    ).hexdigest()[:24]


def _parse_cursor(cursor, bound):
    try:
        version, phase, raw_before, raw_cap, signature = cursor.split(".")
        before, cap = int(raw_before), int(raw_cap)
        if version == "1" and phase in {"s", "v"} and signature == bound:
            if 0 <= before <= MAX_SQLITE_ID and 0 <= cap <= MAX_SQLITE_ID:
                return phase, before, cap
    except (AttributeError, TypeError, ValueError):
        pass
    raise ValueError("Restart this search with a fresh cursor.")


def _candidates(db, phase, before, key, size):
    # Only fetch integer positions and keys until the caller checks a record.
    if phase == "s":
        select = (
            "SELECT rowid AS pos, source_key AS key, proposal_id FROM temporal_evidence"
        )
        where_key, position = "source_key", "rowid"
    else:
        select = "SELECT id AS pos, memory_key AS key, saved_at, origin, restricted FROM memory_source_versions"
        where_key, position = "memory_key", "id"
    params = [before]
    where = f"{position}<=?"
    if key is not None:
        where += f" AND {where_key}=?"
        params.append(key)
    return db.execute(
        f"{select} WHERE {where} ORDER BY {position} DESC LIMIT ?", (*params, size)
    ).fetchall()


def _approved_plan(db, ident, now, allow):
    row = db.execute(
        "SELECT * FROM consolidation_proposals WHERE id=? AND rule='temporal' AND status='accepted'",
        (ident,),
    ).fetchone()
    if row is None:
        return None
    rendered = memory_temporal_store.present(
        db, row, now, MemoryConsolidation._source, _temporal_version
    )
    if rendered is None:
        return None
    plan, sources = rendered
    if not all(allow(k, item) for k, item in sources.items()):
        return None
    return plan, sources


def _superseded(key, ident, rendered, today):
    if rendered is None:
        return None
    plan, sources = rendered
    for change in plan["changes"]:
        when = change["effective_from"]
        if key in change["previous_evidence_keys"] and when <= today[: len(when)]:
            return {
                "kind": "superseded",
                "key": key,
                "proposal_id": ident,
                "source_ref": {"key": key, "proposal_id": ident},
                "value": sources[key]["value"],
                "subject": plan["subject"],
                "relation": change["relation"],
                "target": change["target"],
                "previous": change["previous"],
                "previous_from": change["previous_from"],
                "superseded_on": when,
            }
    return None


def _ancestors(db, anchor, today, checked_plan):
    """Traverse approved edges backward in their own scope. Validate each bridge first."""
    todo = deque([(anchor, None, None)])
    seen = set()
    matched = {}
    remaining = CHAIN_BUDGET
    roles_ready = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='temporal_selection_ready_v2'"
    ).fetchone()
    while todo:
        key, scope, observation = todo.popleft()
        if (key, scope, observation) in seen:
            continue
        seen.add((key, scope, observation))
        params = [key]
        scope_filter = ""
        if scope is not None:
            scope_filter = "AND p.scope=?"
            params.append(scope)
        role_filter = ""
        if roles_ready:
            # A program or tag receipt cannot be a predecessor. The approved
            # role index keeps unrelated receipts outside the traversal budget.
            role = "AND r.role='replacement'" if observation is not None else ""
            role_filter = f"""AND EXISTS (SELECT 1 FROM temporal_source_roles r
                WHERE r.proposal_id=e.proposal_id AND r.source_key=e.source_key {role})"""
        rows = db.execute(
            f"""SELECT e.proposal_id,p.scope FROM temporal_evidence e
            JOIN temporal_plans p ON p.id=e.proposal_id JOIN consolidation_proposals c ON c.id=p.id
            WHERE e.source_key=? {scope_filter} {role_filter} AND c.rule='temporal' AND c.status='accepted'
            ORDER BY e.proposal_id LIMIT ?""",
            (*params, remaining + 1),
        )
        for ident, edge_scope in rows:
            if not remaining:
                return matched, True
            remaining -= 1
            rendered = checked_plan(ident)
            if not rendered:
                continue
            for change in rendered[0]["changes"]:
                when = change["effective_from"]
                if not change["previous_evidence_keys"] or when > today[: len(when)]:
                    continue
                if key in change["evidence_keys"]:
                    if observation is not None and observation != (
                        when,
                        change["value"].casefold(),
                    ):
                        continue
                    earlier = change["previous_evidence_keys"]
                    previous = (change["previous_from"], change["previous"].casefold())
                    todo.extend((k, edge_scope, previous) for k in earlier)
                elif key == anchor and key in change["previous_evidence_keys"]:
                    earlier = [key]
                else:
                    continue
                for old_key in earlier:
                    hit = _superseded(old_key, ident, rendered, today)
                    if hit is None:
                        continue
                    pos = db.execute(
                        "SELECT rowid FROM temporal_evidence WHERE proposal_id=? AND source_key=?",
                        (ident, old_key),
                    ).fetchone()[0]
                    matched[pos] = hit
    return matched, False


def _version_result(db, row, now, days, allow, get_cipher):
    if row["restricted"] or (days > 0 and row["saved_at"] < now - days * 86400):
        return None
    source = MemoryConsolidation._source(db, row["key"], now)
    if source is None or not allow(row["key"], source):
        return None
    cipher = get_cipher()
    if cipher is None:
        return None
    token = db.execute(
        "SELECT ciphertext FROM memory_source_versions WHERE id=?", (row["pos"],)
    ).fetchone()[0]
    try:
        raw = json.loads(cipher.decrypt(token))
    except (InvalidToken, ValueError, RecursionError):
        return None
    if isinstance(raw, dict) and _read_source(json.dumps({"value": raw}), now) is None:
        return None
    return dict(
        kind="version",
        key=row["key"],
        source_ref={"key": row["key"], "version_id": row["pos"]},
        value=raw,
        version_id=row["pos"],
        saved_at=row["saved_at"],
        origin=row["origin"],
    )


def _matches(entry, term):
    fields = (
        "key",
        "value",
        "subject",
        "relation",
        "target",
        "previous",
        "previous_from",
        "superseded_on",
    )
    return any(
        term in _text(entry[field]).casefold()
        for field in fields
        if entry.get(field) is not None
    )


def search_history(
    path,
    query=None,
    *,
    key=None,
    version_id=None,
    proposal_id=None,
    limit=20,
    cursor=None,
    allow_source=None,
    workspace_profiles=None,
):
    """Inspect one bounded page, with live permissions and source revisions checked together."""
    if query is None:
        query = ""
    if not isinstance(query, str) or len(query) > 200 or not 1 <= limit <= 50:
        raise ValueError(
            "Enter a search of 1 to 200 characters and a page size of 1 to 50."
        )
    if key is not None and (not isinstance(key, str) or not key or len(key) > 1024):
        raise ValueError("Invalid memory key.")
    term = query.strip().casefold()
    exact = version_id is not None or proposal_id is not None
    if not key and (not term or exact):
        raise ValueError(
            "Specify a memory key for a direct lookup or enter search text."
        )
    if version_id is not None and (
        type(version_id) is not int or not 1 <= version_id <= MAX_SQLITE_ID
    ):
        raise ValueError("Invalid version reference.")
    if proposal_id is not None and (
        not isinstance(proposal_id, str) or not 1 <= len(proposal_id) <= 128
    ):
        raise ValueError("Invalid observation reference.")
    if exact and (
        cursor is not None or (version_id is not None and proposal_id is not None)
    ):
        raise ValueError("Use one exact reference without a cursor.")
    bound = _binding(term, key)
    position = _parse_cursor(cursor, bound) if cursor is not None else None
    results = []
    done = {"results": results, "next_cursor": None}
    if not path or not Path(path).is_file():
        return done
    path = Path(path).resolve()
    now = time.time()
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    profiles = (
        workspace_profiles
        if workspace_profiles is not None
        else load_workspace_state()[0]
    )

    def allow(k, item):
        values = [k] + [
            item.get(field)
            for field in (
                "source_sync_relative_path",
                "source_path",
                "source",
                "root_source",
                "title",
                "key",
            )
        ]
        return workspace_item_exclusion_reason(
            namespace=item.get("source_sync_namespace"),
            values=values,
            profiles=profiles,
            purpose="default_recall",
        ) is None and (allow_source is None or allow_source(k, item))

    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('memories','memory_source_versions','memory_version_policy','temporal_evidence','temporal_plans','consolidation_proposals')"
            )
        }
        if "memories" not in tables:
            return done
        have_plans = {
            "temporal_evidence",
            "temporal_plans",
            "consolidation_proposals",
        } <= tables
        have_versions = {"memory_source_versions", "memory_version_policy"} <= tables
        days = retention_days(db) if have_versions else 0
        cipher = None
        attempted = False

        def get_cipher():
            nonlocal attempted, cipher
            if not attempted:
                attempted = True
                try:
                    cipher = _cipher(db, path)
                except (OSError, ValueError):
                    pass
            return cipher

        checked = {}

        def checked_plan(ident):
            if ident not in checked:
                checked[ident] = _approved_plan(db, ident, now, allow)
            return checked[ident]

        if key:
            anchor = MemoryConsolidation._source(db, key, now)
            if anchor is None or not allow(key, anchor):
                return done
        if exact:
            entry = None
            if (
                proposal_id is not None
                and have_plans
                and db.execute(
                    "SELECT 1 FROM temporal_evidence WHERE proposal_id=? AND source_key=?",
                    (proposal_id, key),
                ).fetchone()
            ):
                entry = _superseded(key, proposal_id, checked_plan(proposal_id), today)
            if version_id is not None and days:
                row = db.execute(
                    """SELECT id AS pos,memory_key AS key,saved_at,origin,restricted
                    FROM memory_source_versions WHERE id=? AND memory_key=?""",
                    (version_id, key),
                ).fetchone()
                if row:
                    entry = _version_result(db, row, now, days, allow, get_cipher)
            if entry and (not term or _matches(entry, term)):
                results.append(entry)
            return done

        if position is None:
            # A later insertion stays outside the initial result set in either phase.
            cap = (
                db.execute(
                    "SELECT COALESCE(MAX(id),0) FROM memory_source_versions"
                ).fetchone()[0]
                if days
                else 0
            )
            before = (
                db.execute(
                    "SELECT COALESCE(MAX(rowid),0) FROM temporal_evidence"
                ).fetchone()[0]
                if have_plans
                else 0
            )
            phase = "s"
        else:
            phase, before, cap = position
        scoped = {}
        if key and phase == "s" and have_plans and before:
            scoped, truncated = _ancestors(db, key, today, checked_plan)
            if truncated:
                done["chain_limited"] = True
        remaining = SCAN_BUDGET
        while True:
            present = have_plans if phase == "s" else bool(days)
            if key and phase == "s":
                rows = [
                    {"pos": pos}
                    for pos in sorted(scoped, reverse=True)
                    if pos <= before
                ][: remaining + 1]
            else:
                rows = (
                    _candidates(db, phase, before, key, remaining + 1)
                    if present and before
                    else []
                )
            for row in rows:
                if not remaining or len(results) >= limit:
                    return {
                        **done,
                        "next_cursor": f"1.{phase}.{row['pos']}.{cap}.{bound}",
                    }
                remaining -= 1
                if phase == "s" and key:
                    entry = scoped[row["pos"]]
                elif phase == "s":
                    entry = _superseded(
                        row["key"],
                        row["proposal_id"],
                        checked_plan(row["proposal_id"]),
                        today,
                    )
                else:
                    entry = _version_result(db, row, now, days, allow, get_cipher)
                if entry and (not term or _matches(entry, term)):
                    results.append(entry)
            if phase == "v":
                return done
            phase, before = "v", cap
