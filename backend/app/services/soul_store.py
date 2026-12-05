"""The device's editable soul.md and its owner-visible revision history."""

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.utils.deployment_status import resolve_data_root
from app.utils.file_lock import file_lock

DIRECTORY = "identity"
MAX_TEXT = 4000
MAX_NOTE = 600
EXCERPT = 600
EMPTY = {
    "revision": 0,
    "text": "",
    "enabled": True,
    "use_in_chat": True,
    "local_only": False,
}


class RevisionConflict(ValueError):
    pass


def _state(row):
    if row is None:
        return EMPTY.copy()
    return {
        **dict(row),
        "enabled": bool(row["enabled"]),
        "use_in_chat": bool(row["use_in_chat"]),
        "local_only": bool(row["local_only"]),
    }


def _passage_span(text, passage):
    # Preserve offsets in the owner's file even if their editor changed its line endings.
    body = r"\r?\n".join(
        re.escape(line) for line in passage.replace("\r\n", "\n").split("\n")
    )
    boundary = r"(?:\r?\n){2}"
    matches = re.finditer(rf"(?:\A|{boundary})({body})(?=\Z|{boundary})", text)
    first = next(matches, None)
    return first.span(1) if first and next(matches, None) is None else None


def _record(db, state, author, source=None, *, publish=False, observation=None):
    cursor = db.execute(
        "INSERT INTO versions(text, enabled, use_in_chat, local_only, author, source, created_at, pending) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            state["text"],
            state["enabled"],
            state["use_in_chat"],
            state["local_only"],
            author,
            source,
            datetime.now(timezone.utc).isoformat(),
            publish,
        ),
    )
    revision = cursor.lastrowid
    # Once the owner edits or removes a passage, its old tool receipt cannot reclaim it.
    for key, passage in db.execute("SELECT revision,passage FROM authored").fetchall():
        if _passage_span(state["text"], passage) is None:
            db.execute("DELETE FROM authored WHERE revision=?", (key,))
    if observation and _passage_span(state["text"], observation) is not None:
        db.execute("INSERT INTO authored VALUES (?, ?)", (revision, observation))
    return {**state, "revision": revision}


def _publish(db, path, state):
    # The committed revision survives a crash between the journal and the Markdown write.
    revision = state["revision"]
    previous = _state(
        db.execute(
            "SELECT revision,text,enabled,use_in_chat,local_only FROM versions WHERE revision=?",
            (revision - 1,),
        ).fetchone()
    )
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temp = Path(out.name)
            out.write(state["text"].encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        disk = _disk_text(path)
        if disk != state["text"]:
            if (disk or "") == previous["text"]:
                temp.replace(path)
            else:
                # An external editor saved or deleted the file while we were publishing.
                state = _record(db, {**previous, "text": disk or ""}, "user")
        db.execute("UPDATE versions SET pending=0 WHERE revision=?", (revision,))
        db.commit()
        return state
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _directory():
    root = resolve_data_root() / DIRECTORY
    if root.resolve() != root:
        raise PermissionError("The voice directory cannot be redirected.")
    return root


def _disk_text(path):
    try:
        with path.open("rb") as handle:
            raw = handle.read(4 * MAX_TEXT + 1)
    except FileNotFoundError:
        return None
    if len(raw) > 4 * MAX_TEXT:
        raise ValueError(f"soul.md exceeds {MAX_TEXT} characters.")
    text = raw.decode("utf-8")
    if len(text) > MAX_TEXT:
        raise ValueError(f"soul.md exceeds {MAX_TEXT} characters.")
    return text


@contextmanager
def _open():
    root = _directory()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "soul.md"
    journal = root / "versions.sqlite3"
    lock = root / ".lock"
    for entry in (path, journal, lock):
        if entry.resolve() != entry:
            raise PermissionError("A voice file cannot be redirected.")
    with file_lock(lock), closing(sqlite3.connect(journal)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS versions (revision INTEGER PRIMARY KEY, text TEXT NOT NULL, "
            "enabled INTEGER NOT NULL, use_in_chat INTEGER NOT NULL, local_only INTEGER NOT NULL, author TEXT NOT NULL, "
            "source TEXT, created_at TEXT NOT NULL, pending INTEGER NOT NULL)"
        )
        if "local_only" not in {
            col["name"] for col in db.execute("PRAGMA table_info(versions)")
        }:
            # Older versions only offered local inference. Preserve that choice on upgrade.
            db.execute(
                "ALTER TABLE versions ADD COLUMN local_only INTEGER NOT NULL DEFAULT 1"
            )
        db.execute(
            "CREATE TABLE IF NOT EXISTS authored (revision INTEGER PRIMARY KEY, passage TEXT NOT NULL)"
        )
        row = db.execute(
            "SELECT revision,text,enabled,use_in_chat,local_only,pending FROM versions ORDER BY revision DESC LIMIT 1"
        ).fetchone()
        state = _state(row)
        if state.pop("pending", False):
            state = _publish(db, path, state)
        else:
            disk = _disk_text(path) or ""
            if disk != state["text"]:
                state = _record(db, {**state, "text": disk}, "user")
                db.commit()
        yield db, path, state


def _with_history(db, state):
    rows = db.execute(
        "SELECT revision,author,source,created_at FROM versions ORDER BY revision DESC"
    )
    return {**state, "revisions": [dict(row) for row in rows]}


def read_state():
    if not _directory().exists():
        return {**EMPTY, "revisions": []}
    with _open() as (db, _, state):
        return _with_history(db, state)


def access_state():
    try:
        journal = _directory() / "versions.sqlite3"
        if journal.resolve() != journal:
            raise PermissionError("A voice file cannot be redirected.")
        if journal.exists():
            with closing(
                sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)
            ) as db:
                row = db.execute(
                    "SELECT revision,enabled,use_in_chat FROM versions ORDER BY revision DESC LIMIT 1"
                ).fetchone()
            if row:
                return {
                    "revision": row[0],
                    "enabled": bool(row[1]),
                    "use_in_chat": bool(row[2]),
                }
        return {key: EMPTY[key] for key in ("revision", "enabled", "use_in_chat")}
    except (OSError, ValueError, sqlite3.Error):
        # An unreadable optional note must not interrupt an ordinary chat.
        return {"revision": 0, "enabled": False, "use_in_chat": False}


def chat_excerpt(*, hosted: bool) -> tuple[str, bool]:
    try:
        if not _directory().exists():
            return "", False
        with _open() as (_, __, state):
            if not state["use_in_chat"] or (hosted and state["local_only"]):
                return "", False
            text = state["text"].strip()
    except (OSError, ValueError, sqlite3.Error):
        # Settings reports unreadable files. Chat can continue without an excerpt.
        return "", False
    if not text:
        return "", False
    # Prefer complete recent paragraphs. A single long paragraph gets a marked excerpt.
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    recent = paragraphs.pop()
    if len(recent) > EXCERPT:
        prefix = recent[: EXCERPT - 1]
        if not recent[EXCERPT - 1].isspace():
            prefix = re.sub(r"\s+\S+$", "", prefix)
        recent = prefix.rstrip() + "…"
    else:
        while paragraphs and len(paragraphs[-1]) + 2 + len(recent) <= EXCERPT:
            recent = paragraphs.pop() + "\n\n" + recent
    return recent, state["local_only"]


def _version(db, revision):
    if revision == 0:
        return {"revision": 0, "text": ""}
    row = db.execute(
        "SELECT revision,text,author,source,created_at FROM versions WHERE revision=?",
        (revision,),
    ).fetchone()
    if row is None:
        raise KeyError(revision)
    return dict(row)


def read_revision(revision):
    if not _directory().exists() and revision == 0:
        return {"revision": 0, "text": ""}
    if not _directory().exists():
        raise KeyError(revision)
    with _open() as (db, _, __):
        return _version(db, revision)


def _check_revision(state, expected):
    if state["revision"] != expected:
        raise RevisionConflict(
            "soul.md changed. Review the latest version before saving."
        )


def _save(db, path, state, updated, author, source=None, observation=None):
    if state == updated:
        return state
    if len(updated["text"]) > MAX_TEXT:
        raise ValueError(f"soul.md can contain up to {MAX_TEXT} characters.")
    publish = state["text"] != updated["text"] or not path.exists()
    recorded = _record(
        db, updated, author, source, publish=publish, observation=observation
    )
    db.commit()
    if publish:
        actual = _publish(db, path, recorded)
        _check_revision(actual, recorded["revision"])
    return recorded


def update(
    expected_revision,
    *,
    text=None,
    enabled=None,
    use_in_chat=None,
    local_only=None,
    restore_revision=None,
):
    with _open() as (db, path, state):
        _check_revision(state, expected_revision)
        if restore_revision is not None:
            if text is not None:
                raise ValueError("Choose either edited text or a version to restore.")
            text = _version(db, restore_revision)["text"]
        changes = {
            "text": text,
            "enabled": enabled,
            "use_in_chat": use_in_chat,
            "local_only": local_only,
        }
        updated = {**state, **{k: v for k, v in changes.items() if v is not None}}
        recorded = _save(db, path, state, updated, "user")
        return _with_history(db, recorded)


def save_note(
    observation: str,
    *,
    expected_revision: int,
    source: str,
    replaces: str | None = None,
    replaces_revision: int | None = None,
):
    observation = observation.strip()
    if not observation or len(observation) > MAX_NOTE or not source:
        raise ValueError(f"A voice note needs a source and 1–{MAX_NOTE} characters.")
    with _open() as (db, path, state):
        if not state["enabled"]:
            raise PermissionError("Self-authorship is turned off.")
        _check_revision(state, expected_revision)
        current = state["text"]
        if replaces is None and replaces_revision is None:
            separator = "" if not current or current.endswith("\n\n") else "\n\n"
            text = current + separator + observation
        else:
            if replaces is not None and replaces_revision is not None:
                raise ValueError("Choose the previous observation or its revision.")
            if replaces is not None:
                row = db.execute(
                    "SELECT revision,passage FROM authored WHERE replace(passage, ?, ?) = ?",
                    ("\r\n", "\n", replaces.replace("\r\n", "\n")),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT revision,passage FROM authored WHERE revision=?",
                    (replaces_revision,),
                ).fetchone()
            span = _passage_span(current, row["passage"]) if row else None
            if span is None:
                raise ValueError(
                    "That observation no longer identifies an editable Float note."
                )
            if row["passage"] == observation:
                return {"revision": row["revision"]}
            start, end = span
            text = current[:start] + observation + current[end:]
            db.execute("DELETE FROM authored WHERE revision=?", (row["revision"],))
        if _passage_span(text, observation) is None:
            raise ValueError(
                "This note needs distinct wording so its version can identify it."
            )
        recorded = _save(
            db, path, state, {**state, "text": text}, "float", source, observation
        )
        return {"revision": recorded["revision"]}
