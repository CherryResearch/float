import json

import pytest
from app.routers.chat_diagnostics import router
from app.utils import chat_log
from app.utils import conversation_store as store
from app.utils import tool_display_receipts as display
from fastapi import FastAPI
from fastapi.testclient import TestClient

PATH = "/api/chat/tool-display-receipt"
SESSION = "folder/client session sentinel"
MID = "message sentinel"


@pytest.fixture
def env(tmp_path, monkeypatch):
    conv = tmp_path / "conv"
    (conv / "folder").mkdir(parents=True)
    log = tmp_path / "chat.log"
    monkeypatch.setattr(store, "CONV_DIR", conv)
    monkeypatch.setattr(chat_log, "LOG_FILE", log)
    monkeypatch.setattr(display, "budget", display.ReceiptBudget())
    meta = {
        "server_runtime_receipts": {"messages": {MID: {"continuation_trust": "server"}}}
    }
    tool = {
        "name": "list_dir",
        "server_recorded": True,
        "message_id": MID,
        "result": {"text": "tool sentinel"},
    }
    turn = {"id": MID, "role": "ai", "text": "answer sentinel", "tools": [tool]}
    question = {"id": "user", "role": "user", "text": "question sentinel"}
    store._path(SESSION).write_text(json.dumps([question, turn]), encoding="utf8")
    store._meta_path(SESSION).write_text(json.dumps(meta), encoding="utf8")
    payload = {
        "session_id": SESSION,
        "message_id": MID,
        "status": "complete",
        "badge": "none",
        "observation": "first_display",
        "answer_kind": "text",
        "answer_chars": 15,
        "tool_count": 1,
    }
    app = FastAPI()
    app.include_router(router, prefix="/api")
    return TestClient(app), payload, log


def test_bounded_observations_are_joinable_without_input_or_answer(env, monkeypatch):
    client, payload, log = env
    reads = []
    real = display._safe_json

    def count(*args):
        reads.append(args[0])
        return real(*args)

    monkeypatch.setattr(display, "_safe_json", count)
    first = client.post(PATH, json=payload)
    assert first.status_code == 204 and not first.content
    count_after = len(reads)
    assert count_after > 0
    assert client.post(PATH, json=payload).status_code == 204
    assert len(reads) == count_after
    changed = dict(
        payload,
        status="partial",
        badge="partial",
        observation="display_changed",
        answer_kind="count_only",
    )
    assert client.post(PATH, json=changed).status_code == 204
    rows = [json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    assert len(rows) == 2
    for row, source in zip(rows, [payload, changed]):
        assert row.pop("time")
        assert row == {
            "event": "chat_tool_reply_displayed",
            "turn_key": display.turn_key(SESSION, MID),
            **{
                k: v for k, v in source.items() if k not in ("session_id", "message_id")
            },
        }
    assert "sentinel" not in log.read_text(encoding="utf8")


@pytest.mark.parametrize(
    "case",
    [
        "no_store",
        "private_question",
        "no_question",
        "hidden_result",
        "private_answer",
        "private_tool",
        "graph",
        "secret_alias",
        "protected_chat",
        "untrusted",
        "forged",
        "user",
        "unknown",
        "traversal",
        "notool",
        "large_history",
        "large_meta",
        "nostore_header",
    ],
)
def test_private_or_unverified_turns_are_silent(env, monkeypatch, case):
    client, payload, log = env
    path = store._path(SESSION)
    meta_path = store._meta_path(SESSION)
    rows, meta = json.loads(path.read_text()), json.loads(meta_path.read_text())
    turn = rows[-1]
    headers = {}
    if case == "no_store":
        turn["metadata"] = {"no_store": True}
    elif case == "private_question":
        rows[0]["metadata"] = {"headers": {"Cache-Control": "private, no-store"}}
    elif case == "no_question":
        rows.pop(0)
    elif case == "hidden_result":
        turn["tools"][0]["result"]["metadata"] = {"sensitivity": "secret"}
    elif case == "private_answer":
        turn["private_memory_answer"] = "never send"
    elif case == "private_tool":
        turn["tools"][0]["name"] = "search_memory_history"
    elif case == "graph":
        meta["graph_local_only"] = True
    elif case == "secret_alias":
        store._meta_path(SESSION + ".json").write_text('{"privacy_mode":"secret"}')
    elif case == "protected_chat":
        meta["privacy_mode"] = "protected"
    elif case == "untrusted":
        meta["server_runtime_receipts"]["messages"][MID][
            "continuation_trust"
        ] = "invalidated"
    elif case == "forged":
        turn["tools"][0]["client_saved_untrusted"] = True
    elif case == "user":
        turn["role"] = "user"
    elif case == "unknown":
        payload["session_id"] = "absent"
    elif case == "traversal":
        payload["session_id"] = "folder/../" + SESSION
    elif case == "notool":
        turn["tools"] = []
    elif case == "large_history":
        monkeypatch.setattr(display, "MAX_TRANSCRIPT", 12)
    elif case == "large_meta":
        monkeypatch.setattr(display, "MAX_SIDECAR", 12)
    elif case == "nostore_header":
        headers["cache-control"] = "no-store"
    path.write_text(json.dumps(rows))
    meta_path.write_text(json.dumps(meta))
    response = client.post(PATH, json=payload, headers=headers)
    assert response.status_code == 204 and not response.content
    assert not log.exists()
    assert not store._meta_path("absent").exists()


def test_unexpected_fields_values_and_chunked_oversize_never_reach_storage(
    env, monkeypatch
):
    client, payload, log = env
    attempts = []
    monkeypatch.setattr(display, "_safe_json", lambda *args: attempts.append(args))
    for change in [
        {"answer": "content"},
        {"status": "arbitrary"},
        {"answer_chars": True},
        {"answer_chars": 1000001},
        {"tool_count": -1},
        {"answer_kind": {}},
        {"session_id": "x" * 201},
        {"badge": "custom"},
        {"observation": "restored"},
    ]:
        assert client.post(PATH, json={**payload, **change}).status_code == 204
    for headers in [{"sec-fetch-site": "cross-site"}, {"content-type": "text/plain"}]:
        assert client.post(PATH, json=payload, headers=headers).status_code == 204
    assert (
        client.post(
            PATH,
            content=iter([b" " * 1000] * 3),
            headers={"content-type": "application/json"},
        ).status_code
        == 204
    )
    assert not attempts and not log.exists()


def test_request_budget_precedes_lookup_and_recovers(env, monkeypatch):
    client, payload, log = env
    for _ in range(60):
        assert display.budget.admit()
    assert client.post(PATH, json=payload).status_code == 204
    assert not log.exists()
    real = display.time.monotonic

    # Use a local clock proxy so the ASGI runtime's time stays unchanged.
    class Later:
        monotonic = staticmethod(lambda: real() + 61)

    monkeypatch.setattr(display, "time", Later)
    assert client.post(PATH, json=payload).status_code == 204
    assert log.exists()


def test_saved_chat_approval_and_reply_accept_browser_observation(
    monkeypatch, tmp_path
):
    from app.tests.test_tool_continuation_regressions import _prepare_chat_runtime

    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    monkeypatch.setattr(display, "budget", display.ReceiptBudget())
    log = tmp_path / "chat.log"
    monkeypatch.setattr(chat_log, "LOG_FILE", log)
    answers = iter(
        [
            {
                "text": "[[tool_call:0]]",
                "tools_used": [{"name": "tool_info", "args": {"tool_name": "help"}}],
            },
            {"text": "The tool is named Help.", "tools_used": []},
        ]
    )
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *a, **kw: {**next(answers), "metadata": {}},
    )
    client = TestClient(app)
    binding = {"session_id": "regression-session", "message_id": "display-check"}
    generation = {"mode": "api", "model": "test-local-stub", "force_tool_review": True}
    first = client.post(
        "/chat",
        json={
            **binding,
            **generation,
            "message": "Look up the Help tool.",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )
    assert first.status_code == 200, first.text
    (tool,) = first.json()["tools_used"]
    assert tool["name"] == "tool_info" and tool["status"] == "proposed"
    decision = client.post(
        "/tools/decision",
        json={
            **binding,
            "request_id": tool["id"],
            "decision": "accept",
            "name": tool["name"],
            "args": tool["args"],
        },
    )
    assert decision.status_code == 200, decision.text
    finished = decision.json()
    assert finished["status"] == "invoked"
    reply = client.post(
        "/chat/continue",
        json={
            **binding,
            **generation,
            "tools": [
                {**tool, "status": finished["status"], "result": finished["result"]}
            ],
        },
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["metadata"]["tool_continuation_final_answer"] is True
    response = client.post(
        "/chat/tool-display-receipt",
        json={
            **binding,
            "status": "complete",
            "badge": "none",
            "answer_kind": "text",
            "answer_chars": len(body["message"]),
            "tool_count": 1,
            "observation": "first_display",
        },
    )
    assert response.status_code == 204
    events = [json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    (server,) = (row for row in events if row["event"] == "chat_continuation_response")
    (browser,) = (row for row in events if row["event"] == "chat_tool_reply_displayed")
    assert server["turn_key"] == browser["turn_key"]
