"""Bounded, best-effort observations of a browser's rendered tool reply."""

import hashlib
import json
import time
from collections import OrderedDict, deque
from pathlib import Path, PureWindowsPath
from threading import BoundedSemaphore, Lock
from typing import Literal

from app.utils import conversation_store as store
from pydantic import BaseModel, ConfigDict, Field

MAX_BODY = 2048
MAX_TRANSCRIPT = 8 * 1024 * 1024
MAX_SIDECAR = 2 * 1024 * 1024


class DisplayReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    session_id: str = Field(min_length=1, max_length=200)
    message_id: str = Field(min_length=1, max_length=200)
    status: Literal["complete", "partial", "pending", "error", "stopped", "unknown"]
    badge: Literal[
        "none", "partial", "error", "tool_done", "using_tool", "token_cap", "stopped"
    ]
    observation: Literal["first_display", "display_changed"]
    answer_kind: Literal["empty", "count_only", "text"]
    answer_chars: int = Field(ge=0, le=1000000)
    tool_count: int = Field(ge=0, le=256)


def turn_key(session_id: str, message_id: str) -> str:
    pair = json.dumps([session_id, message_id], separators=(",", ":")).encode()
    return hashlib.sha256(pair).hexdigest()[:32]


class ReceiptBudget:
    """Limit disk work and suppress repeated identical observations before looking up a turn."""

    def __init__(self):
        self.lock = Lock()
        self.requests = deque()
        self.recent = OrderedDict()
        self.readers = BoundedSemaphore(2)

    def admit(self):
        now = time.monotonic()
        with self.lock:
            while self.requests and now - self.requests[0] >= 60:
                self.requests.popleft()
            if len(self.requests) >= 60:
                return False
            self.requests.append(now)
            return True

    def reserve(self, fingerprint):
        now = time.monotonic()
        with self.lock:
            if fingerprint in self.recent and now - self.recent[fingerprint] < 60:
                return False
            self.recent[fingerprint] = now
            self.recent.move_to_end(fingerprint)
            if len(self.recent) > 256:
                self.recent.popitem(last=False)
            return True


budget = ReceiptBudget()


def _safe_json(path: Path, limit: int):
    root = store.CONV_DIR.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or resolved != root / path.relative_to(
        store.CONV_DIR
    ):
        raise ValueError("Nonlocal conversation file")
    if path.stat().st_size > limit:
        raise ValueError("Conversation file exceeds diagnostic budget")
    with path.open("rb") as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError("Conversation file exceeds diagnostic budget")
    return json.loads(body)


def _private(row):
    if not isinstance(row, dict):
        return True
    flags = (
        "private",
        "private_memory_history",
        "no_store",
        "no-store",
        "graph_local_only",
        "withheld",
        "hidden",
        "redacted",
        "encrypted",
    )
    return (
        any(row.get(key) for key in flags)
        or row.get("private_memory_answer") is not None
        or any(
            "no-store" in str(row.get(key, "")).lower()
            for key in ("cache_control", "cache-control", "Cache-Control")
        )
        or str(row.get("privacy_mode") or "").lower() not in {"", "default", "public"}
        or str(row.get("sensitivity") or "").lower()
        not in {"", "public", "mundane", "personal"}
    )


def _private_tree(turn):
    # Tool results can carry privacy flags inside a nested result or metadata record.
    remaining = [turn]
    examined = 0
    while remaining:
        node = remaining.pop()
        examined += 1
        if examined > 16384:
            return True
        if isinstance(node, dict):
            if _private(node):
                return True
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        if len(node) + len(remaining) + examined > 16384:
            return True
        remaining.extend(child for child in children if isinstance(child, (dict, list)))
    return False


def _eligible(session: str, mid: str):
    # The store accepts nested chat names. Exclude traversal, devices, aliases for
    # sidecars and Windows streams before constructing a path from browser input.
    parts = session.split("/")
    if any(
        not p
        or p in (".", "..")
        or p[-1] in ". "
        or PureWindowsPath(p).is_reserved()
        or any(ord(c) < 32 or c in '\\:*?"<>|' for c in p)
        for p in parts
    ) or session.lower().removesuffix(".json").endswith(".meta"):
        return False
    canonical = session.removesuffix(".json")
    trusted = False
    for alias in (canonical, canonical + ".json"):
        try:
            meta = _safe_json(store._meta_path(alias), MAX_SIDECAR)
        except FileNotFoundError:
            continue
        if _private(meta):
            return False
        receipt = (
            (meta.get(store.SERVER_RUNTIME_RECEIPTS_KEY) or {})
            .get("messages", {})
            .get(mid)
        )
        if receipt:
            if (
                receipt.get(store.CONTINUATION_TRUST_KEY)
                != store.CONTINUATION_TRUST_SERVER
            ):
                return False
            trusted = True
    if not trusted:
        return False
    transcript = _safe_json(store._path(session), MAX_TRANSCRIPT)
    if not isinstance(transcript, list):
        return False
    matched = [
        i
        for i, row in enumerate(transcript)
        if isinstance(row, dict) and row.get("id") == mid
    ]
    if len(matched) != 1:
        return False
    index = matched[0]
    turn = transcript[index]
    if turn.get("role") not in ("assistant", "ai"):
        return False
    question = next(
        (
            transcript[i]
            for i in range(index - 1, -1, -1)
            if isinstance(transcript[i], dict)
            and transcript[i].get("role") in ("user", "human")
        ),
        None,
    )
    if question is None or _private_tree(question):
        return False
    events = turn.get("tools")
    return (
        isinstance(events, list)
        and any(
            isinstance(e, dict)
            and e.get("server_recorded") is True
            and not e.get(store.CLIENT_SAVED_TOOL_MARKER)
            and e.get("message_id") == mid
            for e in events
        )
        and not any(
            isinstance(e, dict) and e.get("name") == "search_memory_history"
            for e in events
        )
        and not _private_tree(turn)
    )


def record(receipt: DisplayReceipt):
    from app.utils.chat_log import log_event

    shape = receipt.model_dump(exclude={"session_id", "message_id"})
    key = turn_key(receipt.session_id, receipt.message_id)
    fingerprint = (key, *shape.values())
    if not budget.reserve(fingerprint) or not budget.readers.acquire(blocking=False):
        return
    try:
        if _eligible(receipt.session_id, receipt.message_id):
            log_event("chat_tool_reply_displayed", {"turn_key": key, **shape})
    finally:
        budget.readers.release()
