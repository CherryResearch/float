"""Follow one reviewed link to another eligible current source during recall."""

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.services import memory_temporal_store
from app.services.memory_consolidation import MemoryConsolidation, _temporal_version
from app.services.memory_temporal import MAX_SCOPE
from app.services.temporal_recall import source_states
from app.utils.memory_store import SQLITE_EXTENSIONS
from app.utils.workspace_registry import (
    load_workspace_state,
    workspace_item_exclusion_reason,
)


def _eligible(key, item, profiles, require_indexed):
    if require_indexed and not (item.get("vectorize") or item.get("vectorized_at")):
        return False
    paths = [key] + [
        item.get(name)
        for name in (
            "source_sync_relative_path",
            "source_path",
            "source",
            "root_source",
            "title",
            "hint",
        )
    ]
    return (
        workspace_item_exclusion_reason(
            namespace=item.get("source_sync_namespace"),
            values=paths,
            profiles=profiles,
            purpose="default_recall",
        )
        is None
    )


def _support_keys(plan, anchor, today):
    # An expected future program end is evidence for a review date. A future
    # change in someone's status does not establish their current status.
    current = [
        key
        for change in plan["changes"]
        if change["effective_from"] <= today
        for key in change["evidence_keys"]
    ]
    dates = plan["review_evidence_keys"] if plan["review_on"] else []
    if anchor in current:
        return [*dates, *current]
    if anchor in dates:
        return current
    return []


def _from_anchor(db, key, matched, profiles, require_indexed, now, today):
    rows = db.execute(
        """SELECT c.* FROM temporal_evidence e JOIN consolidation_proposals c
            ON c.id=e.proposal_id WHERE e.source_key=? AND c.status='accepted'
            AND c.rule='temporal' AND (c.expires_at IS NULL OR c.expires_at>?)
            ORDER BY c.reviewed_at DESC,c.id LIMIT 6""",
        (key, now),
    )
    for row in rows:
        members = [
            entry[0]
            for entry in db.execute(
                "SELECT source_key FROM temporal_evidence WHERE proposal_id=? LIMIT ?",
                (row["id"], MAX_SCOPE + 1),
            )
        ]
        if len(members) < 2 or len(members) > MAX_SCOPE:
            continue
        # Validate eligibility before opening source wording, including on
        # plans which once referred to a superseded or held observation.
        if any(
            state != "current"
            for state in source_states(db, members, today=today).values()
        ):
            continue
        rendered = memory_temporal_store.present(
            db,
            row,
            now,
            MemoryConsolidation._source,
            _temporal_version,
        )
        if not rendered:
            continue
        plan, sources = rendered
        if not all(
            _eligible(k, item, profiles, require_indexed) for k, item in sources.items()
        ):
            continue
        anchor = sources[key]
        if any(
            (source.get(field) or "") != (anchor.get(field) or "")
            for source in sources.values()
            for field in ("source_sync_namespace", "namespace")
        ):
            continue
        for other in _support_keys(plan, key, today):
            if other in matched:
                continue
            value = sources[other]["value"]
            text = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False)
            )
            evidence = {
                "anchor_ref": {"key": key},
                "source_ref": {"key": other},
                "excerpt": text[:400],
            }
            doc_id = sources[other].get("rag_doc_id")
            if isinstance(doc_id, str) and doc_id:
                evidence["doc_id"] = doc_id
            return evidence
    return None


def reviewed_relationship(
    path, keys, *, workspace_profiles=None, require_indexed=False
):
    """Return one extra current source selected by the owner's reviewed working graph."""
    if not path or Path(path).suffix.lower() not in SQLITE_EXTENSIONS:
        return None
    ranked = list(dict.fromkeys(key for key in keys if isinstance(key, str) and key))
    if not ranked:
        return None
    profiles = (
        workspace_profiles
        if workspace_profiles is not None
        else load_workspace_state()[0]
    )
    now = time.time()
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    try:
        with closing(
            sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05
            )
        ) as db:
            deadline = time.monotonic() + 0.2
            db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            matched = set(ranked)
            for anchor in ranked[:5]:
                extra = _from_anchor(
                    db, anchor, matched, profiles, require_indexed, now, today
                )
                if extra:
                    return extra
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        # Missing, legacy and busy graphs should not prevent ordinary recall.
        return None
    return None
