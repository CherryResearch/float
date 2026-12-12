"""Bounded JSONL chat diagnostics in logs/chat.log and one previous file.

Older event types can include prompt snippets or tool data. Retention here
applies only to these two files, independently of telemetry and chat history.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Iterable

from app.utils.file_lock import file_lock

# Mirror conversation_store's stable project root resolution so logs live in
# the repository's top-level `logs` directory regardless of CWD.
REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_DIR = REPO_ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "chat.log"
MAX_LOG_BYTES = 8 * 1024 * 1024
MAX_RECORD_BYTES = 8 * 1024
_write_lock = threading.Lock()


CHAT_LOGGER = logging.getLogger("float.chat")


def _may_fit(value: object) -> bool:
    """Reject obviously oversized JSON before formatting any string or container."""
    remaining = MAX_RECORD_BYTES
    pending = [value]
    while pending:
        item = pending.pop()
        remaining -= 1
        if isinstance(item, str):
            remaining -= len(item)
        elif isinstance(item, int) and item.bit_length() > 4 * remaining:
            return False
        elif isinstance(item, (dict, list, tuple)):
            children = len(item) * (2 if isinstance(item, dict) else 1)
            if children + len(pending) > remaining:
                return False
            pending.extend(item)
            if isinstance(item, dict):
                pending.extend(item.values())
        if remaining < len(pending):
            return False
    return True


def _truncate(value: object, limit: int = 160) -> str:
    """Return a shortened, single-line representation for console output."""

    if not _may_fit(value):
        return "[details omitted]"
    try:
        text = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
    except Exception:
        text = str(value)
    text = (text or "").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    truncated = text[: limit - 1].rstrip()
    return f"{truncated}…"


def _format_args(args: Dict[str, Any] | Iterable[tuple[str, Any]] | None) -> str:
    if not args:
        return "{}"
    if not _may_fit(args):
        return "[details omitted]"
    try:
        return json.dumps(args, ensure_ascii=False)
    except Exception:
        try:
            return str(dict(args))  # type: ignore[arg-type]
        except Exception:
            return str(args)


def _emit_console(event: str, data: Dict[str, Any]) -> None:
    if not CHAT_LOGGER.handlers and not logging.getLogger().handlers:
        # No handlers configured yet; avoid implicit stream creation.
        return

    session = data.get("session_id") or "-"
    if event == "chat_request":
        model = data.get("model") or "unknown"
        snippet = _truncate(data.get("prompt", ""))
        CHAT_LOGGER.info("[session=%s] prompt (%s): %s", session, model, snippet)
    elif event == "chat_response":
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        status = meta.get("status") if isinstance(meta, dict) else None
        status_part = f" status={status}" if status else ""
        snippet = _truncate(data.get("text", ""))
        CHAT_LOGGER.info("[session=%s] response%s: %s", session, status_part, snippet)
    elif event == "thought_delta":
        offset = data.get("offset")
        offset_part = f"#{offset}" if isinstance(offset, int) else ""
        snippet = _truncate(data.get("thought", ""))
        CHAT_LOGGER.info("[session=%s] thought%s: %s", session, offset_part, snippet)
    elif event == "tool_event":
        name = data.get("name") or data.get("tool") or "unknown"
        status = data.get("status") or data.get("state") or "event"
        message_id = data.get("message_id") or data.get("chain_id") or "-"
        request_id = data.get("request_id") or "-"
        args = _format_args(data.get("args"))
        result = data.get("result")
        result_snippet = _truncate(result) if result is not None else ""
        CHAT_LOGGER.info(
            "[session=%s] tool %s (%s) mid=%s rid=%s args=%s result=%s",
            session,
            name,
            status,
            message_id,
            request_id,
            _truncate(args, 120),
            result_snippet,
        )
    elif event == "history_save":
        count = data.get("messages")
        CHAT_LOGGER.debug("[session=%s] history saved (%s messages)", session, count)


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _record_bytes(record: dict) -> bytes:
    def encode(row: dict) -> bytes:
        return (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")

    # A single large tool result must never bypass rotation. Keep only the
    # event identity when its details would exceed the per-record limit.
    if _may_fit(record):
        row = bytearray()
        for token in json.JSONEncoder(ensure_ascii=False).iterencode(record):
            chunk = token.encode("utf-8")
            if len(row) + len(chunk) + 1 > MAX_RECORD_BYTES:
                break
            row.extend(chunk)
        else:
            row.append(10)
            return bytes(row)
    marker = {
        "time": record["time"],
        "event": str(record["event"])[:64],
        "details_omitted": "record_too_large",
    }
    for key in ("session_id", "message_id", "request_id", "turn_key"):
        value = record.get(key)
        if isinstance(value, str) and len(value) <= 128:
            marker[key] = value
    return encode(marker)


def _compact_legacy_file(path: Path) -> None:
    """Atomically keep whole recent lines without loading an unbounded log."""
    with path.open("rb") as source:
        source.seek(-MAX_LOG_BYTES - 1, 2)
        tail = source.read(MAX_LOG_BYTES + 1).partition(b"\n")[2]
        tail = tail[: tail.rfind(b"\n") + 1]
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(tmp.name)
    try:
        with tmp:
            tmp.write(tail)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _append_record(record: dict) -> None:
    row = _record_bytes(record)
    path = LOG_FILE
    archive = path.with_name(path.name + ".1")
    # Serialize the size check, rotation and write across both threads and
    # worker processes. The separate lock file stays valid across renames.
    with _write_lock, file_lock(path.with_name(path.name + ".lock")):
        size = path.stat().st_size if path.exists() else 0
        if size > MAX_LOG_BYTES:
            _compact_legacy_file(path)
            size = path.stat().st_size
        if size + len(row) > MAX_LOG_BYTES:
            path.replace(archive)
        elif archive.exists() and archive.stat().st_size > MAX_LOG_BYTES:
            _compact_legacy_file(archive)
        with path.open("ab") as stream:
            stream.write(row)


def log_event(event: str, data: Dict[str, Any] | None = None) -> None:
    """Append a structured event to chat.log.

    Parameters
    - event: short event type (e.g., "chat_request", "chat_response", "chat_error").
    - data: optional dictionary with additional context (session_id, snippets, errors).
    """
    record = {
        **(data or {}),
        "time": _now_iso(),
        "event": event,
    }
    try:
        _append_record(record)
    except Exception:
        # Best-effort logging only; never raise.
        pass
    try:
        _emit_console(event, record)
    except Exception:
        # Console logging should never interfere with main flow.
        pass


def log_chat_request(session_id: str, prompt_snippet: str, model: str | None) -> None:
    log_event(
        "chat_request",
        {"session_id": session_id, "prompt": prompt_snippet, "model": model},
    )


def log_chat_response(
    session_id: str, text_snippet: str, meta: Dict[str, Any] | None
) -> None:
    # Trim overly large metadata; keep a shallow copy
    safe_meta: Dict[str, Any] | None = None
    if isinstance(meta, dict) and not _may_fit(meta):
        safe_meta = meta  # The bounded writer will omit this event's details.
    elif isinstance(meta, dict):
        try:
            safe_meta = {
                k: (v if isinstance(v, (str, int, float, bool)) else str(v))
                for k, v in meta.items()
            }
        except Exception:
            safe_meta = None
    log_event(
        "chat_response",
        {"session_id": session_id, "text": text_snippet, "metadata": safe_meta},
    )


def log_continuation_outcome(
    session_id: str, message_id: str, metadata: Dict[str, Any]
) -> None:
    """Record what the continuation returned without copying model or tool content."""
    from app.utils.tool_display_receipts import turn_key

    status = metadata.get("status")
    reason = metadata.get("continuation_stop_reason")
    log_event(
        "chat_continuation_response",
        {
            "session_id": session_id,
            "message_id": message_id,
            "turn_key": turn_key(session_id, message_id),
            "status": (
                status
                if status in ("complete", "partial", "pending", "error", "stopped")
                else "unknown"
            ),
            "final_answer": (
                metadata["tool_continuation_final_answer"]
                if isinstance(metadata.get("tool_continuation_final_answer"), bool)
                else None
            ),
            "stop_reason": (
                reason
                if reason
                in (
                    "empty_after_tool_results",
                    "newer_conversation_turn",
                    "tool_continuation_round_limit",
                )
                else None
            ),
        },
    )


def log_thought_delta(
    session_id: str,
    thought: str,
    message_id: str | None = None,
    offset: int | None = None,
) -> None:
    payload: Dict[str, Any] = {"session_id": session_id, "thought": thought}
    if message_id:
        payload["message_id"] = message_id
    if offset is not None:
        payload["offset"] = offset
    log_event("thought_delta", payload)
    try:
        from app.utils import conversation_timeline

        conversation_timeline.log_thought(
            session_id=session_id,
            message_id=message_id,
            thought=thought,
            offset=offset,
            source="chat",
        )
    except Exception:
        pass


def log_history_save(session_id: str, count: int) -> None:
    log_event("history_save", {"session_id": session_id, "messages": count})


def log_tool_event(
    session_id: str | None,
    name: str,
    status: str,
    *,
    args: Dict[str, Any] | None = None,
    result: Any | None = None,
    message_id: str | None = None,
    request_id: str | None = None,
) -> None:
    payload: Dict[str, Any] = {
        "session_id": session_id or "-",
        "name": name,
        "status": status,
    }
    if message_id:
        payload["message_id"] = message_id
    if request_id:
        payload["request_id"] = request_id
    if args is not None:
        payload["args"] = args
    if result is not None:
        payload["result"] = (
            result
            if isinstance(result, (str, int, float, bool)) or not _may_fit(result)
            else str(result)
        )
    log_event("tool_event", payload)
    try:
        from app.utils import conversation_timeline

        conversation_timeline.log_tool(
            session_id=session_id,
            message_id=message_id,
            request_id=request_id,
            name=name,
            status=status,
            args=args,
            result=result,
            source="chat",
        )
    except Exception:
        pass
