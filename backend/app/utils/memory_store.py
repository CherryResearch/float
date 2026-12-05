import json
import logging
import os
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Optional, Union

from . import memory_versions
from .file_lock import file_lock

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_DATABASES_DIR = DEFAULT_DATA_DIR / "databases"
DEFAULT_MEMORY_FILE = DEFAULT_DATABASES_DIR / "memory.sqlite3"
LEGACY_MEMORY_FILE = DEFAULT_DATA_DIR / "memory.json"
LEGACY_MEMORY_SQLITE = DEFAULT_DATA_DIR / "memory.sqlite3"
SQLITE_EXTENSIONS = {".db", ".sqlite", ".sqlite3"}

PathLike = Union[str, os.PathLike[str]]


def resolve_path(path: Optional[PathLike] = None) -> Path:
    """Return a fully-resolved path for the memory store, ensuring the parent directory exists."""
    if path is not None:
        candidate = Path(path)
    else:
        env_override = os.getenv("FLOAT_MEMORY_FILE")
        candidate = Path(env_override) if env_override else DEFAULT_MEMORY_FILE
    candidate = candidate.expanduser()
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(
            "memory_store: unable to create parent directory %s: %s",
            candidate.parent,
            exc,
        )
    return candidate


def _is_sqlite_path(path: Path) -> bool:
    return path.suffix.lower() in SQLITE_EXTENSIONS


def _load_json(target: Path) -> Dict[str, Any]:
    if not target.exists():
        return {}
    try:
        with target.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        logger.warning(
            "memory_store.load: expected dict in %s, received %s",
            target,
            type(data).__name__,
        )
    except Exception as exc:
        logger.warning("memory_store.load: failed to read %s (%s)", target, exc)
    return {}


def _ensure_sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            key TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            created_at REAL,
            updated_at REAL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memories_updated_at ON memories(updated_at)"
    )


def _sqlite_item(value: Any) -> dict:
    return value if isinstance(value, dict) else {"value": value}


def same_snapshot_item(left: Any, right: Any) -> bool:
    if left is right:
        return True
    if left != right:
        return False
    # Rows with equal timestamps can still differ by a JSON type in their wording.
    left_value = left.get("value") if isinstance(left, dict) else left
    right_value = right.get("value") if isinstance(right, dict) else right
    return left_value is right_value or memory_versions.same_wording(
        left_value, right_value
    )


def _decode_sqlite_item(payload: str) -> dict:
    try:
        return _sqlite_item(json.loads(payload))
    except (TypeError, ValueError):
        return {"value": payload}


def _load_sqlite(target: Path) -> Dict[str, Any]:
    if not target.exists():
        legacy = LEGACY_MEMORY_FILE
        if legacy.exists():
            legacy_data = _load_json(legacy)
            if legacy_data:
                legacy_data = {
                    key: _sqlite_item(value) for key, value in legacy_data.items()
                }
                _save_sqlite(legacy_data, target)
                return legacy_data
        legacy_sqlite = LEGACY_MEMORY_SQLITE
        if legacy_sqlite.exists():
            legacy_data = _load_sqlite(legacy_sqlite)
            if legacy_data:
                _save_sqlite(legacy_data, target)
                return legacy_data
        return {}
    data: Dict[str, Any] = {}
    try:
        with sqlite3.connect(str(target)) as conn:
            _ensure_sqlite_schema(conn)
            cur = conn.execute("SELECT key, payload FROM memories")
            for key, payload in cur.fetchall():
                data[str(key)] = _decode_sqlite_item(payload)
    except Exception as exc:
        logger.warning("memory_store.load: failed to read %s (%s)", target, exc)
    return data


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except Exception:
        return None


def _merge_json_edits(store, previous, target):
    try:
        with target.open(encoding="utf-8") as stream:
            current = json.load(stream)
    except FileNotFoundError:
        current = {}
    if not isinstance(current, dict):
        raise ValueError("Expected an object in the existing JSON memory store.")

    # Compare the actual JSON representation. This covers datetime values and
    # preserves distinctions such as false versus the number zero.
    def encoded(items, key):
        if key not in items:
            return None
        return json.dumps(items[key], sort_keys=True, default=_default_serializer)

    changed = False
    for key in previous.keys() | store.keys():
        before = encoded(previous, key)
        if encoded(store, key) == before:
            continue
        if encoded(current, key) != before:
            raise MemoryWriteConflict(
                "This memory changed on disk. Reload it before editing."
            )
        changed = True
        if key in store:
            current[key] = store[key]
        else:
            del current[key]
    return current if changed else None


def _save_json(
    store: Dict[str, Any], target: Path, *, previous=None, checked=False
) -> None:
    tmp_path = None
    try:
        with file_lock(target.with_name(f".{target.name}.lock")):
            output = (
                store
                if previous is None
                else _merge_json_edits(store, previous, target)
            )
            if output is None:
                return
            with NamedTemporaryFile(
                mode="w",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                encoding="utf-8",
                delete=False,
            ) as stream:
                tmp_path = Path(stream.name)
                json.dump(output, stream, indent=2, default=_default_serializer)
                stream.flush()
                os.fsync(stream.fileno())
            tmp_path.replace(target)
    except Exception as exc:
        logger.warning("memory_store.save: failed to persist %s (%s)", target, exc)
        if checked or previous is not None:
            raise
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "memory_store.save: failed to remove temporary file %s", tmp_path
                )


def _save_sqlite(
    store: Dict[str, Any], target: Path, *, source_edit=None, rename=None, previous=None
) -> None:
    change_counts: Dict[str, int] = {}
    try:
        with sqlite3.connect(str(target)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_sqlite_schema(conn)
            cur = conn.execute("SELECT key, payload FROM memories")
            existing_payloads = {str(row[0]): str(row[1]) for row in cur.fetchall()}
            existing = set(existing_payloads)
            incoming = {str(key) for key in store.keys()}
            stale = existing - incoming
            writes = incoming
            if previous is not None:
                # A manager owns edits since its last snapshot. Another process may
                # have saved unrelated memories and their private revisions meanwhile.
                stale = set(previous) - incoming
                writes = {
                    key
                    for key in incoming
                    if key not in previous
                    or not same_snapshot_item(store[key], previous[key])
                }
                for key in writes | stale:
                    if (key in previous) != (key in existing) or (
                        key in previous
                        and not same_snapshot_item(
                            _decode_sqlite_item(existing_payloads[key]),
                            _sqlite_item(previous[key]),
                        )
                    ):
                        raise MemoryWriteConflict(
                            "This memory changed on disk. Reload it before editing."
                        )
            if rename:
                memory_versions.move(conn, *rename)
            if stale:
                conn.executemany(
                    "DELETE FROM memories WHERE key = ?",
                    [(key,) for key in stale],
                )
            now = time.time()
            rows = []
            serialized_payloads: Dict[str, str] = {}
            for key, item in store.items():
                key_str = str(key)
                if key_str not in writes:
                    continue
                payload = json.dumps(item, indent=2, default=_default_serializer)
                serialized_payloads[key_str] = payload
                if isinstance(item, dict):
                    created_at = _safe_float(item.get("created_at")) or now
                    updated_at = _safe_float(item.get("updated_at")) or created_at
                else:
                    created_at = now
                    updated_at = now
                rows.append((key_str, payload, created_at, updated_at))
            from app.services.memory_consolidation import selection_scopes_for_write

            selection_scopes = selection_scopes_for_write(
                conn, serialized_payloads, existing_payloads, now
            )
            conn.executemany(
                """
                INSERT INTO memories (key, payload, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    payload=excluded.payload,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at
                """,
                rows,
            )
            for scope, key in selection_scopes:
                if conn.execute(
                    "INSERT OR IGNORE INTO temporal_inputs VALUES(?,?)", (scope, key)
                ).rowcount:
                    conn.execute(
                        "INSERT OR IGNORE INTO temporal_dirty VALUES(?)", (scope,)
                    )
            if source_edit is not None:
                prior_payload = existing_payloads.get(source_edit[0])
                memory_versions.append(
                    conn,
                    target,
                    *source_edit,
                    _decode_sqlite_item(prior_payload)
                    if prior_payload is not None
                    else None,
                )
            conn.commit()
            created = writes - existing
            updated = {
                key
                for key in writes & existing
                if existing_payloads.get(key) != serialized_payloads.get(key)
            }
            change_counts = {
                "before_count": len(existing),
                "after_count": len(existing - stale | writes),
                "created_count": len(created),
                "updated_count": len(updated),
                "deleted_count": len(stale),
                "changed_count": len(created) + len(updated) + len(stale),
            }
    except Exception as exc:
        logger.warning("memory_store.save: failed to persist %s (%s)", target, exc)
        if source_edit is not None or rename is not None or previous is not None:
            raise
        return
    if change_counts.get("changed_count"):
        _record_content_free_write_event(target, change_counts)


def _record_content_free_write_event(target: Path, counts: Dict[str, int]) -> None:
    """Record mutation counts only when the store belongs to a Float deployment."""
    candidates = [target.parent]
    if target.parent.name.lower() == "databases":
        candidates.insert(0, target.parent.parent)
    data_root = next(
        (
            candidate
            for candidate in candidates
            if (candidate / "deployment.json").is_file()
        ),
        None,
    )
    if data_root is None:
        return
    deleted_count = int(counts.get("deleted_count") or 0)
    before_count = int(counts.get("before_count") or 0)
    if deleted_count >= 2 and deleted_count * 2 >= max(before_count, 1):
        event_type = "data.bulk_replace"
    elif deleted_count:
        event_type = "data.delete"
    else:
        event_type = "data.update"
    try:
        from app.utils.deployment_event_store import record_event

        record_event(
            event_type=event_type,
            data_root=data_root,
            sections=["memories"],
            counts=counts,
        )
    except Exception:
        # The primary write already committed. Provenance failure must be visible,
        # but cannot safely roll back the separate memory database at this point.
        logger.warning(
            "memory_store.save: failed to record deployment event for %s",
            target,
            exc_info=True,
        )


def load(path: Optional[PathLike] = None) -> Dict[str, Any]:
    """Load the persisted memory store from disk."""
    target = resolve_path(path)
    if _is_sqlite_path(target):
        return _load_sqlite(target)
    return _load_json(target)


class MemoryWriteConflict(ValueError):
    """Another writer already changed this memory since it was loaded."""


def save(
    store: Dict[str, Any],
    path: Optional[PathLike] = None,
    *,
    source_edit=None,
    rename=None,
    previous=None,
) -> None:
    """Persist the provided memory store snapshot to disk atomically."""
    target = resolve_path(path)
    if _is_sqlite_path(target):
        _save_sqlite(
            store, target, source_edit=source_edit, rename=rename, previous=previous
        )
    else:
        _save_json(
            store,
            target,
            previous=previous,
            checked=source_edit is not None or rename is not None,
        )


def _default_serializer(obj: Any) -> Any:
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return str(obj)


__all__ = ["resolve_path", "load", "save"]
