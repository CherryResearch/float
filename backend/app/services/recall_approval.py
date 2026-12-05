"""Issue short-lived approvals for the exact local recall preview shown before a turn."""

import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException


def private_preview_source(item):
    if not isinstance(item, dict):
        return False
    for meta in (item, item.get("value")):
        if not isinstance(meta, dict):
            continue
        if (
            meta.get("local_only")
            or meta.get("graph_local_only")
            or any(
                str(meta.get(field) or "").casefold()
                in {"secret", "protected", "private", "local_only"}
                for field in ("sensitivity", "privacy", "privacy_mode")
            )
        ):
            return True
    return False


def _review_key(data_dir):
    # All workers of an installation must validate the same receipt. Store only
    # its random signing key; prompts, previews and decisions never enter this DB.
    path = Path(data_dir) / "databases" / "recall_review.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS signing_key (id INTEGER PRIMARY KEY, key BLOB NOT NULL)"
        )
        db.execute("INSERT OR IGNORE INTO signing_key VALUES (1, randomblob(32))")
        return db.execute("SELECT key FROM signing_key WHERE id=1").fetchone()[0]


def check_recall_review(
    *,
    data_dir,
    chat_request,
    session_uuid,
    destination,
    owner_request,
    configured_model,
    matches,
    raw_matches,
    prompt,
    sources,
):
    request_data = chat_request.model_dump(mode="json", exclude={"recall_review"})
    binding = [
        request_data,
        session_uuid,
        destination,
        owner_request,
        configured_model,
        prompt,
        sources,
        [
            [
                hit.get("id"),
                hit.get("source"),
                hit.get("source_ref"),
                raw.get("text"),
                (hit.get("metadata") or {}).get("content_hash"),
            ]
            for hit, raw in zip(matches, raw_matches)
        ],
    ]
    digest = hashlib.sha256(
        json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()
    ).digest()
    key = _review_key(data_dir)

    def token(stamp):
        mac = hmac.digest(key, str(stamp).encode() + b":" + digest, "sha256").hex()
        return f"{stamp}.{mac}"

    now = int(time.time())
    decision = chat_request.recall_review
    if decision and decision.decision == "include":
        epoch, _, _ = decision.id.partition(".")
        if epoch.isascii() and epoch.isdigit() and 0 <= now - int(epoch) <= 900:
            if hmac.compare_digest(token(int(epoch)).encode(), decision.id.encode()):
                return

    raise HTTPException(
        status_code=409,
        detail={
            "code": "recall_review_required",
            "message_id": chat_request.message_id,
            "review_id": token(now),
            "sources": sources,
        },
    )
