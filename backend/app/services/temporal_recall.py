"""Choose current source keys from decisions, without reading memory wording."""

import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from app.utils.memory_store import SQLITE_EXTENSIONS

_RANK = {"current": 0, "future": 1, "pending": 2, "superseded": 3, "unavailable": 4}
_ACCEPTED = {"accepted", "accepted_detached"}


class _SourceRole(NamedTuple):
    key: str
    role: str
    observed: str
    effective: str
    decision: str
    reviewed_at: float
    created_at: float
    proposal_id: str


def _batches(values, size=256):
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _markers(items):
    return ",".join("?" for _ in items)


def _selection(rows, today):
    # The proposal receipt outlives its readable graph edge. An ineligible or
    # deleted replacement still prevents an earlier observation from returning.
    accepted = [r for r in rows if r.decision in _ACCEPTED and r.effective <= today]
    if accepted:
        latest = max(
            accepted, key=lambda r: (r.effective, r.reviewed_at, r.proposal_id)
        ).proposal_id
        return {
            r.key
            for r in accepted
            if r.role == "replacement" and r.proposal_id == latest
        }
    previous = [r for r in rows if r.role == "previous" and r.observed <= today]
    # Backfilling an older observation cannot silently replace the source
    # selected when the first pending decisions were prepared.
    first = min(previous, key=lambda r: (r.created_at, r.observed, r.key), default=None)
    return {first.key} if first else set()


def source_states(db, keys, *, today=None):
    """Map related candidate keys to their allowed role in one read snapshot."""
    keys = set(keys)
    if not keys:
        return {}
    today = today or datetime.now(timezone.utc).date().isoformat()
    schema = {
        r[0]
        for r in db.execute(
            """SELECT name FROM sqlite_master WHERE name IN
        ('temporal_selection_ready_v2','temporal_source_roles','temporal_inputs','temporal_evidence','temporal_source_transitions')"""
        )
    }
    result = {}
    if "temporal_selection_ready_v2" not in schema:
        for table in schema:
            for batch in _batches(keys):
                rows = db.execute(
                    f"SELECT DISTINCT source_key FROM {table} WHERE source_key IN ({_markers(batch)})",
                    batch,
                )
                result.update((key, "unavailable") for (key,) in rows)
        return result
    if not db.execute("SELECT 1 FROM temporal_source_roles LIMIT 1").fetchone():
        return result

    # Large recent/fuzzy inventories can contain tens of thousands of keys.
    # For these, walk the narrow role metadata once, not an IN list per note.
    if len(keys) > 1024:
        scopes = {
            r[0] for r in db.execute("SELECT DISTINCT scope FROM temporal_source_roles")
        }
    else:
        scopes = set()
        for batch in _batches(keys):
            for table in ("temporal_source_roles", "temporal_inputs"):
                scopes.update(
                    r[0]
                    for r in db.execute(
                        f"SELECT DISTINCT scope FROM {table} WHERE source_key IN ({_markers(batch)})",
                        batch,
                    )
                )

    def mark(key, state):
        if key in keys and _RANK[state] > _RANK.get(result.get(key), -1):
            result[key] = state

    for batch in _batches(scopes):
        placeholders = _markers(batch)
        roles = defaultdict(list)
        for scope, *record in db.execute(
            f"""SELECT r.scope,r.source_key,r.role,r.observed_on,r.effective_on,
                p.status,COALESCE(p.reviewed_at,0),p.created_at,p.id FROM temporal_source_roles r
                JOIN consolidation_proposals p ON p.id=r.proposal_id WHERE r.scope IN ({placeholders})""",
            batch,
        ):
            roles[scope].append(_SourceRole(*record))
        for records in roles.values():
            unresolved = [
                r.reviewed_at
                for r in records
                if r.role == "unavailable" and r.decision != "stale"
            ]
            # A newer explicit review can resolve a legacy receipt whose
            # evidence was no longer readable when the installation upgraded.
            confirmed = [
                r.reviewed_at
                for r in records
                if r.role != "unavailable"
                and r.decision in _ACCEPTED
                and r.effective <= today
            ]
            unknown = bool(unresolved and max(unresolved) >= max(confirmed, default=0))
            selected = _selection(records, today)
            for r in records:
                if unknown:
                    mark(r.key, "unavailable")
                elif r.key in selected:
                    mark(r.key, "current")
                elif (
                    r.role == "previous"
                    and r.decision in _ACCEPTED
                    and r.effective <= today
                ):
                    mark(r.key, "superseded")
                else:
                    mark(r.key, "future" if r.observed > today else "pending")
        # A conflicting source may yield no proposal. Once indexed, it cannot
        # bypass the accepted choice merely because it lacked a reviewable edge.
        for scope, key in db.execute(
            f"""SELECT i.scope,i.source_key FROM temporal_inputs i
            WHERE i.scope IN ({placeholders}) AND NOT EXISTS (SELECT 1 FROM temporal_source_roles r
                    WHERE r.source_key=i.source_key AND r.scope=i.scope)""",
            batch,
        ):
            if scope in roles:
                mark(key, "pending")
    return result


def has_reviewed_predecessor(path, key):
    """Check the accepted relationship without opening earlier wording."""
    if not path or not key or Path(path).suffix.lower() not in SQLITE_EXTENSIONS:
        return False
    try:
        with closing(
            sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1
            )
        ) as db:
            db.execute("BEGIN")
            return source_states(db, [key]).get(key) == "current" and bool(
                db.execute(
                    """SELECT 1 FROM temporal_source_roles r JOIN consolidation_proposals c ON c.id=r.proposal_id
                   WHERE r.source_key=? AND r.role='replacement' AND c.status='accepted'
                   AND r.effective_on<=strftime('%Y-%m-%d','now')
                   AND EXISTS (SELECT 1 FROM temporal_source_roles s WHERE s.proposal_id=r.proposal_id
                               AND s.scope=r.scope AND s.role='previous' AND s.source_key<>r.source_key)
                   LIMIT 1""",
                    (key,),
                ).fetchone()
            )
    except (OSError, sqlite3.Error):
        return False


def current_source_states(path, keys):
    keys = set(filter(None, keys))
    if not path or not keys:
        return {}
    path = Path(path)
    if path.suffix.lower() not in SQLITE_EXTENSIONS:
        return {}
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)
        ) as db:
            deadline = time.monotonic() + 0.25
            db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
            db.execute("BEGIN")
            return source_states(db, keys)
    except (OSError, sqlite3.Error):
        return dict.fromkeys(keys, "unavailable")
