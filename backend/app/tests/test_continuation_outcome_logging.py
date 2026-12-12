import asyncio
import json

import pytest
from app import routes
from app.models import ChatResponse
from app.utils import chat_log
from app.utils.tool_display_receipts import turn_key
from fastapi.responses import JSONResponse


@pytest.mark.parametrize(
    ("status", "final", "reason"),
    [
        ("partial", False, "empty_after_tool_results"),
        ("complete", True, None),
        ("pending", False, None),
    ],
)
def test_continuation_records_outcome_without_content(
    monkeypatch, tmp_path, status, final, reason
):
    path = tmp_path / "diagnostic.jsonl"
    monkeypatch.setattr(chat_log, "LOG_FILE", path)
    response = ChatResponse(
        message="sample private answer",
        thought="sample private text",
        metadata={
            "status": status,
            "tool_continuation_final_answer": final,
            "continuation_stop_reason": reason,
            "arbitrary": "private metadata",
        },
    )

    async def finish(*_args):
        return response

    monkeypatch.setattr(routes, "_chat_continue_locked", finish)
    payload = routes.ChatContinueRequest(session_id="session", message_id="turn")
    assert asyncio.run(routes.chat_continue(None, payload)) is response
    row = json.loads(path.read_text(encoding="utf-8"))
    assert row.pop("time")
    assert row == {
        "event": "chat_continuation_response",
        "session_id": "session",
        "message_id": "turn",
        "turn_key": turn_key("session", "turn"),
        "status": status,
        "final_answer": final,
        "stop_reason": reason,
    }


@pytest.mark.parametrize(
    "response",
    [
        JSONResponse({"message": "private"}, headers={"Cache-Control": "no-store"}),
        ChatResponse(message="notice", private_memory_answer="private"),
        ChatResponse(message="notice", metadata={"private_memory_history": True}),
    ],
)
def test_private_continuation_does_not_record_outcome(monkeypatch, tmp_path, response):
    path = tmp_path / "diagnostic.jsonl"
    monkeypatch.setattr(chat_log, "LOG_FILE", path)

    async def finish(*_args):
        return response

    monkeypatch.setattr(routes, "_chat_continue_locked", finish)
    payload = routes.ChatContinueRequest(session_id="session", message_id="turn")
    assert asyncio.run(routes.chat_continue(None, payload)) is response
    assert not path.exists()
