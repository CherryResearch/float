"""Device-local source wording. Recall and sync read only the memories table."""

import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_DAYS = -1
RETENTION_DAYS = {-1, 0, 7, 30, 90, 365, 1095, 1825}
# The original value 1 remains private even in the per-key management view.
# Search-only restrictions preserve that view for other excluded wording.
RESTRICT_OWNER = 1
RESTRICT_SEARCH = 2


class HistoryKeyUnavailable(ValueError):
    pass


def same_wording(left, right):
    """Compare source JSON with its value types intact, including nested values."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            same_wording(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same_wording(a, b) for a, b in zip(left, right)
        )
    return left == right


def _capture_restriction(item):
    sensitivity = str(item.get("sensitivity") or "mundane").strip().lower()
    if sensitivity == "secret":
        return RESTRICT_OWNER
    if (
        sensitivity not in {"mundane", "personal", "public"}
        or any(
            item.get(flag)
            for flag in ("encrypted", "rag_excluded", "self_originated", "archived")
        )
        or item.get("pruned_at") is not None
    ):
        return RESTRICT_SEARCH
    return 0


def ensure_schema(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS memory_source_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, memory_key TEXT NOT NULL,
        saved_at REAL NOT NULL, ciphertext BLOB NOT NULL, restricted INTEGER NOT NULL DEFAULT 0,
        origin TEXT NOT NULL)"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS memory_versions_by_key
        ON memory_source_versions(memory_key, id DESC)"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS memory_versions_by_age
        ON memory_source_versions(saved_at)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS memory_version_policy (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), days INTEGER NOT NULL)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS memory_history_seen(
        memory_key TEXT PRIMARY KEY, last_version_id INTEGER)"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS memory_versions_delete_source
        AFTER DELETE ON memories BEGIN
        DELETE FROM memory_source_versions WHERE memory_key=OLD.key;
        DELETE FROM memory_history_seen WHERE memory_key=OLD.key; END"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS memory_versions_hide_secret
        AFTER UPDATE OF payload ON memories
        WHEN json_valid(NEW.payload) AND json_extract(NEW.payload,'$.sensitivity')='secret'
        BEGIN UPDATE memory_source_versions SET restricted=1 WHERE memory_key=NEW.key; END"""
    )


def retention_days(db):
    row = db.execute(
        "SELECT days FROM memory_version_policy WHERE singleton=1"
    ).fetchone()
    return row[0] if row else DEFAULT_DAYS


def expire(db, days):
    if days == 0:
        db.execute("DELETE FROM memory_source_versions")
    elif days > 0:
        db.execute(
            "DELETE FROM memory_source_versions WHERE saved_at < ?",
            (time.time() - days * 86400,),
        )


def _cipher(db, path, *, create=False):
    key_path = Path(str(path) + ".history.key")
    try:
        key = key_path.read_bytes()
    except FileNotFoundError:
        if (
            not create
            or db.execute("SELECT 1 FROM memory_source_versions LIMIT 1").fetchone()
        ):
            raise HistoryKeyUnavailable(
                "Restore this device's memory history key to save and read source versions."
            ) from None
        # Publish a complete key before committing any ciphertext.
        key = Fernet.generate_key()
        fd, name = tempfile.mkstemp(dir=key_path.parent, suffix=".history.key")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(key)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, key_path)
        finally:
            Path(name).unlink(missing_ok=True)
    try:
        return Fernet(key)
    except ValueError:
        raise HistoryKeyUnavailable(
            "The local memory history key could not be read. Restore the matching key."
        ) from None


def append(db, path, memory_key, raw_value, previous):
    ensure_schema(db)
    days = retention_days(db)
    expire(db, days)
    first = db.execute(
        "INSERT OR IGNORE INTO memory_history_seen(memory_key) VALUES(?)", (memory_key,)
    ).rowcount
    if days == 0:
        return
    cipher = _cipher(db, path, create=True)
    previous_version = db.execute(
        """SELECT v.ciphertext FROM memory_source_versions v JOIN memory_history_seen s
           ON s.memory_key=v.memory_key AND s.last_version_id=v.id WHERE s.memory_key=?""",
        (memory_key,),
    ).fetchone()
    if previous_version is not None:
        try:
            previous_wording = json.loads(cipher.decrypt(previous_version[0]))
        except InvalidToken:
            raise HistoryKeyUnavailable(
                "Restore the matching history key or delete the unreadable version."
            ) from None
        if same_wording(previous_wording, raw_value):
            return
    entries = []
    if first and previous is not None:
        if (
            isinstance(previous, dict)
            and "value" in previous
            and not previous.get("encrypted")
        ):
            entries.append(
                (
                    "previously_stored",
                    previous["value"],
                    _capture_restriction(previous),
                )
            )
    origin = "original" if first and previous is None else "as_entered"
    source = db.execute(
        "SELECT payload FROM memories WHERE key=?", (memory_key,)
    ).fetchone()
    if source is None:
        return
    current_restriction = _capture_restriction(json.loads(source[0]))
    entries.append((origin, raw_value, 0))
    for origin, value, restricted in entries:
        encoded = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
        row = db.execute(
            """INSERT INTO memory_source_versions(memory_key,saved_at,ciphertext,restricted,origin)
            VALUES(?,?,?,?,?)""",
            (
                memory_key,
                time.time(),
                cipher.encrypt(encoded),
                restricted | current_restriction,
                origin,
            ),
        )
        db.execute(
            "UPDATE memory_history_seen SET last_version_id=? WHERE memory_key=?",
            (row.lastrowid, memory_key),
        )


def move(db, old_key, new_key):
    # Older stores can rename an item before recording their first version.
    ensure_schema(db)
    db.execute(
        "UPDATE memory_source_versions SET memory_key=? WHERE memory_key=?",
        (new_key, old_key),
    )
    db.execute(
        "UPDATE memory_history_seen SET memory_key=? WHERE memory_key=?",
        (new_key, old_key),
    )


class MemoryVersions:
    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("BEGIN IMMEDIATE")
        from app.utils.memory_store import _ensure_sqlite_schema

        _ensure_sqlite_schema(db)
        ensure_schema(db)
        return db

    def page(self, key, limit=20, offset=0):
        with closing(self._connect()) as db, db:
            days = retention_days(db)
            expire(db, days)
            count = db.execute(
                "SELECT count(*) FROM memory_source_versions WHERE memory_key=?", (key,)
            ).fetchone()[0]
            rows = db.execute(
                """SELECT id,saved_at,ciphertext,restricted,origin FROM memory_source_versions
                   WHERE memory_key=? ORDER BY id DESC LIMIT ? OFFSET ?""",
                (key, limit, offset),
            ).fetchall()
            result = []
            cipher = None
            for version_id, saved_at, token, restricted, origin in rows:
                row = {
                    "id": version_id,
                    "key": key,
                    "version_id": version_id,
                    "source_ref": {"key": key, "version_id": version_id},
                    "saved_at": saved_at,
                    "origin": origin,
                }
                if restricted & RESTRICT_OWNER:
                    result.append({**row, "restricted": True})
                    continue
                try:
                    cipher = cipher or _cipher(db, self.path)
                    row["value"] = json.loads(cipher.decrypt(token))
                except (OSError, ValueError, InvalidToken):
                    row["locked"] = True
                result.append(row)
            return {"versions": result, "total": count, "days": days}

    def set_retention(self, days):
        if days not in RETENTION_DAYS:
            raise ValueError("Unsupported retention period")
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO memory_version_policy(singleton,days) VALUES(1,?)",
                (days,),
            )
            if days == 0:
                db.execute(
                    "INSERT OR IGNORE INTO memory_history_seen(memory_key) SELECT key FROM memories"
                )
            expire(db, days)
        return {"days": days}

    def policy(self):
        with closing(self._connect()) as db, db:
            return {"days": retention_days(db)}

    def remove(self, key, version=None):
        with closing(self._connect()) as db, db:
            if version is None:
                db.execute(
                    "INSERT OR IGNORE INTO memory_history_seen(memory_key) SELECT key FROM memories WHERE key=?",
                    (key,),
                )
                deleted = db.execute(
                    "DELETE FROM memory_source_versions WHERE memory_key=?", (key,)
                )
            else:
                deleted = db.execute(
                    "DELETE FROM memory_source_versions WHERE memory_key=? AND id=?",
                    (key, version),
                )
            return {"deleted": deleted.rowcount}

    def maintain(self):
        # Opening an older install alone should not create history or a key.
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_source_versions'"
            ).fetchone():
                expire(db, retention_days(db))
