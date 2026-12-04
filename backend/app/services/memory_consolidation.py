"""Reviewable, local links over the canonical memory rows in the same SQLite file."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services import memory_temporal_store as temporal_store
from app.services.memory_temporal import observations
from app.utils import memory_store, memory_versions

MAX_BATCH = 100
MAX_PAYLOAD_BYTES = 256 * 1024
SOURCE_FIELDS = (
    "value",
    "created_at",
    "sensitivity",
    "encrypted",
    "pruned_at",
    "archived",
    "rag_excluded",
    "tags",
    "namespace",
    "category",
    "lifecycle",
    "review_at",
    "decay_at",
    "end_time",
    "self_originated",
)
# Stable, source-grounded categories. Unknown topics are left to the user.
TAG_WORDS = {
    "preference": {"prefer", "prefers", "preference", "preferences", "pref"},
    "project": {"project", "projects"},
    "recipe": {"recipe", "recipes"},
    "task": {"todo", "task", "tasks", "deadline"},
    "contact": {"contact", "contacts"},
}
RULES = {
    "duplicate": (
        "Link matching memories",
        "These sources have matching content.",
        "same_content_as",
    ),
    "similar": (
        "Review similar wording",
        "The ordered terms match after light wording changes. Accept to link these two sources as similar.",
        "similar_wording",
    ),
    "tag": (
        "Add a working tag",
        "The source names this category and has no tags.",
        "tagged_as",
    ),
    "due": (
        "Flag for review",
        "The source has reached its review date.",
        "needs_review",
    ),
    "empty": (
        "Flag for clarification",
        "The source contains no usable value.",
        "needs_review",
    ),
    "temporal": (
        "Review a change over time",
        "Compare the dated evidence before changing the working graph.",
        "temporal_update",
    ),
    "temporal_due": (
        "Recheck a dated relationship",
        "The source-backed review date has arrived. Check the evidence and acknowledge the review or add a correction.",
        "needs_review",
    ),
    "temporal_conflict": (
        "Clarify conflicting observations",
        "These sources report different states for the same period. Review or correct their wording. Acknowledging keeps the selected source.",
        "needs_review",
    ),
}


class ReviewConflict(ValueError):
    """The requested transition no longer matches the source or decision."""


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _wording_hash(value: Any) -> str | None:
    """A narrow fingerprint for wording changes, never a semantic equivalence test."""
    if not isinstance(value, str) or len(value) > 1200:
        return None
    text = unicodedata.normalize("NFC", value).casefold().strip()
    if re.search(
        r"\b(no|not|never|neither|nor|cannot|without|unless|except|avoid|excluding)\b|n['’]t\b",
        text,
    ):
        return None
    text = re.sub(
        r"^(?:(?:could|would|can) you\s+)?(?:please\b[,\s]*|kindly\s+)", "", text
    )
    text = re.sub(r"\bin order to\b", "to", text)
    text = re.sub(r"\bprior to\b", "before", text)
    text = re.sub(r"\butili[sz]e\b", "use", text)
    # Keep quantities, math symbols, units and word order so different facts
    # don't collapse just because they share many words.
    tokens = re.findall(r"[+-]?\d+(?:[.,:/-]\d+)*|\w+|[^\w\s.,!?;:]", text)
    terms = [word for word in tokens if word not in {"a", "an", "the"}]
    if not 5 <= len(terms) <= 100 or len(set(terms)) < 4:
        return None
    return _digest(terms)


def _timestamp(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError, OverflowError):
        try:
            date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return (
                date if date.tzinfo else date.replace(tzinfo=timezone.utc)
            ).timestamp()
        except (ValueError, OverflowError, OSError):
            return None


def _expiry(item: dict) -> float | None:
    if item.get("lifecycle") == "prunable":
        return _timestamp(item.get("decay_at"))
    # Legacy end_time records may still be awaiting normal lifecycle migration.
    if not item.get("lifecycle"):
        return _timestamp(item.get("end_time"))
    return None


def _read_source(payload: Any, now: float) -> dict | None:
    if not isinstance(payload, str):
        return None
    try:
        item = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    return item if eligible_source_value(item, now) else None


def eligible_source_value(item: Any, now: float) -> bool:
    """Check the current record before using its wording for graph evidence."""
    if (
        not isinstance(item, dict)
        or any(
            item.get(field)
            for field in (
                "encrypted",
                "archived",
                "rag_excluded",
                "self_originated",
            )
        )
        or item.get("pruned_at") is not None
    ):
        return False
    if str(item.get("sensitivity") or "mundane").strip().lower() not in {
        "public",
        "mundane",
        "personal",
    }:
        return False
    value = item.get("value")
    if isinstance(value, dict):
        for field in ("privacy", "sensitivity", "privacy_mode"):
            if str(value.get(field) or "").strip().lower() in {"protected", "secret"}:
                return False
        if value.get("self_originated"):
            return False
    expiry = _expiry(item)
    if expiry is not None and expiry <= now:
        return False
    return True


def _version(item: dict) -> str:
    return _digest([item.get(field) for field in SOURCE_FIELDS])


def _temporal_version(item: dict) -> str:
    # The date of a saved observation may be needed when wording is undated.
    return _digest(
        [
            _version(item),
            item.get("wording_updated_at")
            or item.get("updated_at")
            or item.get("created_at"),
        ]
    )


def selection_scopes_for_write(db, payloads, previous, now):
    """Recognize competing sources in known scopes before the next worker pass."""
    if (
        not payloads
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='temporal_role_scopes'"
        ).fetchone()
    ):
        return []
    if not db.execute("SELECT 1 FROM temporal_source_roles LIMIT 1").fetchone():
        return []
    result = []
    for key, payload in payloads.items():
        prior = previous.get(key)
        if prior == payload or len(payload) > MAX_PAYLOAD_BYTES:
            continue
        item = _read_source(payload, now)
        if item is None:
            continue
        old = (
            _read_source(prior, now)
            if prior and len(prior) <= MAX_PAYLOAD_BYTES
            else None
        )
        if (
            old is not None
            and memory_versions.same_wording(old.get("value"), item.get("value"))
            and (
                old.get("wording_updated_at")
                or old.get("updated_at")
                or old.get("created_at")
            )
            == (
                item.get("wording_updated_at")
                or item.get("updated_at")
                or item.get("created_at")
            )
        ):
            # A metadata edit can invalidate the reviewed edge; retain its known
            # scope without parsing the wording again.
            scopes = {
                r[0]
                for r in db.execute(
                    "SELECT scope FROM temporal_inputs WHERE source_key=?", (key,)
                )
            }
        else:
            scopes = {fact.scope for fact in observations(key, item)}
        for scope in scopes:
            if db.execute(
                "SELECT 1 FROM temporal_source_roles WHERE scope=? LIMIT 1", (scope,)
            ).fetchone():
                result.append((scope, key))
    return result


def source_changed_sql(*, include_wording_date=False):
    fields = ", ".join(f"'$.{field}'" for field in SOURCE_FIELDS)
    comparison = (
        f"json_extract(OLD.payload,{fields}) IS NOT json_extract(NEW.payload,{fields})"
    )
    if include_wording_date:

        def wording_date(row):
            return f"COALESCE(json_extract({row}.payload,'$.wording_updated_at'),json_extract({row}.payload,'$.updated_at'),json_extract({row}.payload,'$.created_at'))"

        comparison += f' OR {wording_date("OLD")} IS NOT {wording_date("NEW")}'
    return f"""OLD.key IS NOT NEW.key OR CASE WHEN OLD.payload IS NEW.payload THEN 0
        WHEN NOT json_valid(OLD.payload) OR NOT json_valid(NEW.payload) THEN 1
        ELSE {comparison} END"""


def _preview(item: dict) -> str:
    value = item.get("value")
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return " ".join(value.split())[:220]


def _suggest_tag(key: str, item: dict) -> str | None:
    value = item.get("value")
    fields = value if isinstance(value, dict) else {}
    if item.get("tags") or fields.get("tags"):
        return None
    source_text = fields.get("text") if isinstance(value, dict) else value
    evidence = " ".join(
        str(text or "")
        for text in (
            key,
            item.get("category"),
            item.get("namespace"),
            fields.get("category"),
            fields.get("namespace"),
            fields.get("type"),
            source_text,
        )
    )[:4000]
    words = set(re.findall(r"[a-z]+", evidence.lower()))
    return next((tag for tag, aliases in TAG_WORDS.items() if words & aliases), None)


class MemoryConsolidation:
    """Pending suggestions and approved edges share one decision record.

    Keys, fingerprints, decisions and review dates are persisted. Display text
    is joined from eligible current sources. The scanner never writes a source.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.suffix.lower() not in memory_store.SQLITE_EXTENSIONS:
            raise ValueError("Memory consolidation requires a SQLite memory store.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            installed = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE name IN ('temporal_selection_ready_v2','temporal_selection_migration')"
                )
            }
        if "temporal_selection_ready_v2" in installed:
            return
        if "temporal_selection_migration" in installed:
            with self._connection(write=True) as db:
                temporal_store.upgrade_selection(
                    db, time.time(), self._source, _temporal_version
                )
            return
        with self._connection(write=True) as db:
            memory_store._ensure_sqlite_schema(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS consolidation_signatures (
                source_key TEXT PRIMARY KEY, content_hash TEXT NOT NULL, expires_at REAL, wording_hash TEXT
            )"""
            )
            if "wording_hash" not in {
                row["name"]
                for row in db.execute("PRAGMA table_info(consolidation_signatures)")
            }:
                db.execute(
                    "ALTER TABLE consolidation_signatures ADD COLUMN wording_hash TEXT"
                )
            # Install ordinary SQLite triggers; memory writers need no custom functions.
            invalidation = """
                UPDATE consolidation_proposals SET status='stale',
                    source_a=NULL, source_b=NULL, tag=NULL, expires_at=NULL
                    WHERE (source_a=OLD.key OR source_b=OLD.key) AND rule NOT IN ('temporal','temporal_due');
                DELETE FROM consolidation_signatures WHERE source_key=OLD.key;
            """
            db.executescript(
                f"""
                BEGIN IMMEDIATE;
                CREATE INDEX IF NOT EXISTS consolidation_by_content
                    ON consolidation_signatures(content_hash, source_key);
                CREATE INDEX IF NOT EXISTS consolidation_by_wording
                    ON consolidation_signatures(wording_hash,source_key) WHERE wording_hash IS NOT NULL;
                CREATE TABLE IF NOT EXISTS consolidation_proposals (
                    id TEXT PRIMARY KEY, rule TEXT NOT NULL, tag TEXT,
                    source_a TEXT, revision_a TEXT NOT NULL, source_b TEXT, revision_b TEXT,
                    status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL,
                    reviewed_at REAL, expires_at REAL
                );
                CREATE INDEX IF NOT EXISTS consolidation_by_a ON consolidation_proposals(source_a);
                CREATE INDEX IF NOT EXISTS consolidation_by_b ON consolidation_proposals(source_b);
                CREATE INDEX IF NOT EXISTS consolidation_by_status
                    ON consolidation_proposals(status,created_at,id);
                CREATE INDEX IF NOT EXISTS consolidation_accepted_a ON consolidation_proposals
                    (source_a COLLATE NOCASE,id) WHERE status='accepted';
                CREATE INDEX IF NOT EXISTS consolidation_accepted_b ON consolidation_proposals
                    (source_b COLLATE NOCASE,id) WHERE status='accepted';
                CREATE INDEX IF NOT EXISTS consolidation_accepted_tag ON consolidation_proposals
                    (tag COLLATE NOCASE,id) WHERE status='accepted';
                DROP TRIGGER IF EXISTS consolidation_source_removed;
                DROP TRIGGER IF EXISTS consolidation_source_changed;
                CREATE TRIGGER IF NOT EXISTS consolidation_source_removed AFTER DELETE ON memories
                BEGIN {invalidation} END;
                CREATE TRIGGER IF NOT EXISTS consolidation_source_changed
                AFTER UPDATE OF key,payload ON memories
                WHEN {source_changed_sql()}
                BEGIN {invalidation} END;
                {temporal_store.schema(source_changed_sql(include_wording_date=True))}
            """
            )
            temporal_store.upgrade_selection(
                db, time.time(), self._source, _temporal_version
            )

    @classmethod
    def upgrade_existing(cls, path):
        """On startup, migrate old reviewed stores even without an active job."""
        if not path.is_file():
            return
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            names = {
                name
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE name IN ('temporal_plans','temporal_selection_ready_v2')"
                )
            }
        if names == {"temporal_plans"}:
            cls(path)
            return True
        return False

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def _source(db, key, now):
        if key is None:
            return None
        row = db.execute(
            "SELECT payload FROM memories WHERE key=? AND length(CAST(payload AS BLOB))<=?",
            (key, MAX_PAYLOAD_BYTES),
        ).fetchone()
        return _read_source(row["payload"], now) if row else None

    def _offer(self, db, rule, sources, now, tag=None):
        keys = sorted(sources)
        versions = [_version(sources[key]) for key in keys]
        proposal_id = _digest([rule, tag, list(zip(keys, versions))])
        expiries = [_expiry(item) for item in sources.values()]
        expires_at = min((n for n in expiries if n is not None), default=None)
        # A source can be changed then put back. It needs a fresh human decision.
        cursor = db.execute(
            """INSERT INTO consolidation_proposals
               (id,rule,tag,source_a,revision_a,source_b,revision_b,created_at,expires_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET status='pending',source_a=excluded.source_a,
               source_b=excluded.source_b,tag=excluded.tag,created_at=excluded.created_at,
               reviewed_at=NULL,expires_at=excluded.expires_at
               WHERE consolidation_proposals.status='stale'""",
            (
                proposal_id,
                rule,
                tag,
                keys[0],
                versions[0],
                keys[1] if len(keys) > 1 else None,
                versions[1] if len(keys) > 1 else None,
                now,
                expires_at,
            ),
        )
        return cursor.rowcount

    def _scan_one(self, db, key, item, now):
        created = 0
        value = item.get("value")
        empty = (
            value is None
            or value == {}
            or value == []
            or (isinstance(value, str) and not value.strip())
        )
        if empty:
            created += self._offer(db, "empty", {key: item}, now)
        else:
            # Keep punctuation, case and structured fields; a link records matching
            # wording, not equivalence of two beliefs. No source gets deleted.
            digest = _digest(value.strip() if isinstance(value, str) else value)
            wording = _wording_hash(value)
            expires_at = _expiry(item)
            db.execute(
                """INSERT OR REPLACE INTO consolidation_signatures
                   (source_key,content_hash,expires_at,wording_hash) VALUES (?,?,?,?)""",
                (key, digest, expires_at, wording),
            )
            # One indexed predecessor per rule, with exact matches taking priority.
            # Only the canonical source is re-read; the index stores hashes alone.
            for column, fingerprint, rule in (
                ("content_hash", digest, "duplicate"),
                ("wording_hash", wording, "similar"),
            ):
                if fingerprint is None:
                    continue
                anchor = db.execute(
                    f"""SELECT source_key FROM consolidation_signatures
                        WHERE {column}=? AND source_key < ?
                        AND (expires_at IS NULL OR expires_at>?) ORDER BY source_key LIMIT 1""",
                    (fingerprint, key, now),
                ).fetchone()
                if not anchor:
                    continue
                other = self._source(db, anchor["source_key"], now)
                if other is None:
                    continue
                other_value = other.get("value")
                actual = (
                    _digest(
                        other_value.strip()
                        if isinstance(other_value, str)
                        else other_value
                    )
                    if rule == "duplicate"
                    else _wording_hash(other_value)
                )
                if actual == fingerprint:
                    created += self._offer(
                        db, rule, {key: item, anchor["source_key"]: other}, now
                    )
                    break
            tag = _suggest_tag(key, item)
            if tag:
                created += self._offer(db, "tag", {key: item}, now, tag)
        review_at = _timestamp(item.get("review_at"))
        if review_at is not None and review_at <= now and not empty:
            created += self._offer(db, "due", {key: item}, now)
        return created

    def scan_batch(self, cursor: str = "", limit: int = 50, *, connection=None) -> dict:
        if not 1 <= limit <= MAX_BATCH:
            raise ValueError(f"Batch size must be between 1 and {MAX_BATCH}.")
        if connection is None:
            with self._connection(write=True) as db:
                return self.scan_batch(cursor, limit, connection=db)
        db = connection
        now = time.time()
        rows = db.execute(
            """SELECT key, CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload END AS payload
               FROM memories WHERE key>? ORDER BY key LIMIT ?""",
            (MAX_PAYLOAD_BYTES, cursor, limit + 1),
        ).fetchall()
        created = 0
        eligible = 0
        batch = rows[:limit]
        for row in batch:
            item = _read_source(row["payload"], now)
            if item is not None:
                eligible += 1
                created += self._scan_one(db, row["key"], item, now)
                temporal_store.index_observations(db, row["key"], item)
        done = len(rows) <= limit
        if done:
            temporal_created, more_scopes = temporal_store.reconcile(
                db, now, limit, self._source, _temporal_version, _expiry, self._offer
            )
            created += temporal_created
            created += self.release_due(db, now, limit)
            done = not more_scopes
        return dict(
            scanned=len(batch),
            eligible=eligible,
            created=created,
            pending=self.pending_count(connection=db),
            done=done,
            next_cursor=batch[-1]["key"] if batch else cursor,
        )

    @classmethod
    def release_due(cls, db, now, limit):
        return temporal_store.release_due(
            db, now, limit, cls._source, _temporal_version, _expiry
        )

    def pending_count(self, *, connection=None):
        if connection is None:
            with self._connection() as db:
                return self.pending_count(connection=db)
        return connection.execute(
            """SELECT COUNT(*) FROM consolidation_proposals WHERE status='pending'
               AND (expires_at IS NULL OR expires_at>?)""",
            (time.time(),),
        ).fetchone()[0]

    @classmethod
    def _present(cls, db, row, now):
        keys = []
        previews = []
        status = row["status"]
        label, reason, predicate = RULES[row["rule"]]
        extra = {}
        kind = row["rule"]
        if row["rule"] in {"temporal", "temporal_due"}:
            kind = "temporal"
            rendered = temporal_store.present(
                db,
                row,
                now,
                cls._source,
                _temporal_version,
            )
            if rendered is None:
                status = "stale"
            else:
                plan, sources = rendered
                keys = list(sources)
                previews = [
                    dict(key=key, preview=_preview(item))
                    for key, item in sources.items()
                ]
                if row["rule"] == "temporal":
                    relation = plan["changes"][0]["relation"]
                    label = (
                        "Review program relationships"
                        if relation in {"Enrollment", "Primary activity"}
                        else f"Update {relation.lower()} over time"
                    )
                extra["temporal"] = plan
        else:
            if row["rule"] == "temporal_conflict":
                extra["acknowledgment_only"] = True
            if predicate == "needs_review":
                kind = "review"
            for suffix in ("a", "b"):
                key = row[f"source_{suffix}"]
                if key is None:
                    continue
                source = cls._source(db, key, now)
                if source is None or _version(source) != row[f"revision_{suffix}"]:
                    status = "stale"
                    break
                keys.append(key)
                previews.append(dict(key=key, preview=_preview(source)))
        stale = status == "stale"
        return dict(
            id=row["id"],
            revision=_digest([row["created_at"], row["reviewed_at"], status]),
            kind=kind,
            status=status,
            label=label,
            reason="The source changed or is unavailable." if stale else reason,
            predicate=predicate,
            tag=None if stale else row["tag"],
            source_keys=[] if stale else keys,
            source_previews=[] if stale else previews,
            created_at=row["created_at"],
            reviewed_at=row["reviewed_at"],
            **extra,
        )

    def page(self, status="pending", limit=50, offset=0, *, query=""):
        if status not in {"pending", "accepted", "dismissed", "stale"}:
            raise ValueError("Unknown review status.")
        if not 1 <= limit <= MAX_BATCH or offset < 0:
            raise ValueError("Invalid review page.")
        now = time.time()
        prefix = query.strip()
        if len(prefix) > 200 or (prefix and status != "accepted"):
            raise ValueError(
                "Filter accepted relationships by a tag or memory key of up to 200 characters."
            )
        with self._connection() as db:
            where = "status=? AND (expires_at IS NULL OR expires_at>?)"
            args = [status, now]
            if status == "stale":
                where = "status IN ('stale','accepted_detached') AND (expires_at IS NULL OR expires_at>?)"
                args = [now]
            if prefix:
                pattern = (
                    prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                    + "%"
                )
                # Each branch uses its own prefix index. UNION counts a relationship
                # once even if its tag and both keys start with the same string.
                branches = [
                    f"SELECT id FROM consolidation_proposals INDEXED BY consolidation_accepted_{index} "
                    f"WHERE status='accepted' AND {column} LIKE ? ESCAPE '!'"
                    for column, index in (
                        ("tag", "tag"),
                        ("source_a", "a"),
                        ("source_b", "b"),
                    )
                ]
                branches.append(
                    "SELECT proposal_id AS id FROM temporal_evidence WHERE source_key LIKE ? ESCAPE '!'"
                )
                where += " AND id IN (" + " UNION ".join(branches) + ")"
                args.extend([pattern] * len(branches))
            total = db.execute(
                f"SELECT COUNT(*) FROM consolidation_proposals WHERE {where}",
                args,
            ).fetchone()[0]
            rows = db.execute(
                f"SELECT * FROM consolidation_proposals WHERE {where} ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                (*args, limit, offset),
            )
            items = [self._present(db, row, now) for row in rows]
        return dict(
            proposals=[item for item in items if item["status"] == status],
            total=total,
            limit=limit,
            offset=offset,
        )

    def decide(self, proposal_id: str, decision: str, *, revision: str | None = None):
        if decision not in {"accept", "dismiss", "reopen"}:
            raise ValueError("Choose accept, dismiss, or reopen.")
        target = {"accept": "accepted", "dismiss": "dismissed", "reopen": "pending"}[
            decision
        ]
        with self._connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM consolidation_proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise KeyError(proposal_id)
            now = time.time()
            current = self._present(db, row, now)
            if current["status"] == target:
                return current
            if (
                (revision is not None and revision != current["revision"])
                or current["status"] == "stale"
                or (decision != "reopen" and current["status"] != "pending")
            ):
                raise ReviewConflict(
                    "The source or its review decision changed. Refresh the review."
                )
            db.execute(
                "UPDATE consolidation_proposals SET status=?,reviewed_at=? WHERE id=?",
                (target, now, proposal_id),
            )
            if row["rule"] in {"temporal", "temporal_due"}:
                temporal_store.decision_changed(
                    db, proposal_id, target, current["temporal"]["review_on"]
                )
            current.update(
                status=target,
                reviewed_at=now,
                revision=_digest([row["created_at"], now, target]),
            )
            return current

    @classmethod
    def reviewed_duplicate_neighbors(cls, path, ranked_keys):
        """Read current, approved exact links only between already-matched keys."""
        keys = list(dict.fromkeys(key for key in ranked_keys if key))[:64]
        if not path or len(keys) < 2:
            return {}
        now = time.time()
        try:
            path = Path(path)
            if (
                path.suffix.lower() not in memory_store.SQLITE_EXTENSIONS
                or not path.is_file()
            ):
                return {}
            uri = path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
                deadline = time.monotonic() + 0.1
                db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                placeholders = ",".join("?" for _ in keys)
                rows = db.execute(
                    f"""SELECT source_a, revision_a, source_b, revision_b
                        FROM consolidation_proposals INDEXED BY consolidation_by_a
                        WHERE rule='duplicate' AND status='accepted'
                        AND source_a IN ({placeholders}) AND source_b IN ({placeholders})
                        AND (expires_at IS NULL OR expires_at>?)
                        ORDER BY source_a,source_b LIMIT 512""",
                    (*keys, *keys, now),
                )
                versions = {}
                neighbors = {}
                for left, left_version, right, right_version in rows:
                    if left == right:
                        continue
                    for key in (left, right):
                        if key not in versions:
                            source = cls._source(db, key, now)
                            versions[key] = (
                                _version(source) if source is not None else None
                            )
                    if not left_version or versions[left] != left_version:
                        continue
                    if not right_version or versions[right] != right_version:
                        continue
                    neighbors.setdefault(left, set()).add(right)
                    neighbors.setdefault(right, set()).add(left)
                return neighbors
        except (OSError, ValueError, sqlite3.Error, RecursionError):
            # An unavailable, legacy or incomplete working graph cannot block recall.
            return {}

    def augment_projection(self, graph):
        """Expose accepted relations only between sources visible in this local memory view."""
        by_key = {
            n["label"]: n["id"] for n in graph["nodes"] if n.get("type") == "memory"
        }
        if not by_key:
            return graph
        placeholders = ",".join("?" for _ in by_key)
        anchors = {}
        links = []
        dated_links = {}
        now = time.time()
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT * FROM consolidation_proposals WHERE status='accepted'
                    AND source_a IN ({placeholders}) AND (expires_at IS NULL OR expires_at>?)
                    ORDER BY created_at DESC,id LIMIT 1000""",
                (*by_key, now),
            )
            for row in rows:
                edge = self._present(db, row, now)
                if edge["status"] != "accepted" or any(
                    k not in by_key for k in edge["source_keys"]
                ):
                    continue
                keys = edge["source_keys"]
                if edge.get("acknowledgment_only"):
                    continue
                if edge["kind"] == "temporal":
                    if edge["predicate"] == "temporal_update":
                        temporal_store.project(edge, by_key, anchors, dated_links)
                    continue
                if len(keys) == 2:
                    target = by_key[keys[1]]
                else:
                    label = edge["tag"] or "Needs review"
                    target = f"memory:reviewed:{_digest(label)[:18]}"
                    anchors[target] = dict(
                        id=target,
                        label=label,
                        type="reviewed_anchor",
                        graph_key="memory",
                        level=1,
                    )
                links.append(
                    dict(
                        source=by_key[keys[0]],
                        target=target,
                        weight=1.0,
                        type="explicit",
                        category=edge["predicate"],
                        graph_key="memory",
                        proposal_id=edge["id"],
                    )
                )
        links.extend(dated_links.values())
        graph["nodes"].extend(anchors.values())
        graph["links"].extend(links)
        graph["metadata"]["reviewed_edge_count"] = len(links)
        graph["metadata"]["anchor_count"] += len(anchors)
        graph["metadata"]["explicit_edge_count"] += len(links)
        return graph

    @classmethod
    def extend_existing_projection(cls, path, graph):
        path = Path(path)
        if (
            path.suffix.lower() not in memory_store.SQLITE_EXTENSIONS
            or not path.is_file()
        ):
            return graph
        db = sqlite3.connect(path)
        try:
            installed = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='consolidation_proposals'"
            ).fetchone()
        finally:
            db.close()
        return cls(path).augment_projection(graph) if installed else graph
