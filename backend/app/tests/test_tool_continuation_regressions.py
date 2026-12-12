import asyncio
import importlib

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize("rounds", [0, 12])
@pytest.mark.parametrize("truncated", [False, True])
def test_unfinished_listing_answer_preserves_returned_entries(
    monkeypatch, tmp_path, rounds, truncated
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Which files are in this folder?"},
            {
                "id": "a",
                "role": "ai",
                "text": "Requested tool list_dir.",
                "metadata": {"tool_continuation_rounds": rounds},
            },
        ],
    )
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs["context"])
        return {"text": "", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "listing",
                    "name": "list_dir",
                    "args": {"path": "."},
                    "status": "invoked",
                    "result": {
                        "ok": True,
                        "data": {
                            "count": 2,
                            "truncated": truncated,
                            "entries": [
                                {
                                    "name": "notes",
                                    "read_path": "workspace/notes",
                                    "type": "directory",
                                },
                                {
                                    "name": "profile.txt",
                                    "read_path": "workspace/profile.txt",
                                    "type": "file",
                                },
                            ],
                        },
                    },
                }
            ],
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert "workspace/notes" in payload["message"]
    assert "workspace/profile.txt" in payload["message"]
    assert "count=2" not in payload["message"]
    assert ("listing incomplete" in payload["message"]) is truncated
    assert payload["metadata"]["status"] == "partial"
    assert payload["metadata"].get("tool_continuation_final_answer") is not True
    assert len(calls) == (2 if rounds == 0 else 0)
    assert (
        store.load_conversation("regression-session")[-1]["text"] == payload["message"]
    )


@pytest.mark.parametrize("rounds", [0, 12])
@pytest.mark.parametrize(
    "blocked", [None, "withheld", "no_store", "private_receipt", "failed"]
)
def test_partial_recall_search_preview_respects_returned_visibility(
    monkeypatch, tmp_path, rounds, blocked
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Find the project notes."},
            {
                "id": "a",
                "role": "ai",
                "text": "Requested tool recall.",
                "metadata": {"tool_continuation_rounds": rounds},
            },
        ],
    )
    monkeypatch.setitem(app.state.config, "server_url", "http://127.0.0.1:18000/v1")
    calls = []

    def generate(*args, **kwargs):
        calls.append(True)
        return {"text": "", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    tool = {
        "id": "recall-search",
        "name": "recall",
        "args": {"query": "project notes"},
        "mode": "server",
        "status": "error" if blocked == "failed" else "invoked",
        "result": {
            "ok": blocked != "failed",
            "data": {
                "mode": "hybrid",
                "value": {"arbitrary": "STRUCTURED_VALUE_MUST_NOT_APPEAR"},
                "matches": [
                    {
                        "source_ref": {"key": "project_notes"},
                        "snippet": "UNCLASSIFIED_LOCAL_SNIPPET_MUST_NOT_APPEAR",
                    },
                    {
                        "source_ref": {"knowledge_id": "public-doc-7"},
                        "source": "Public project overview",
                        "snippet": "The approved project overview is ready.",
                        "metadata": {"sensitivity": "mundane"},
                    },
                    {
                        "source_ref": {"key": "WITHHELD_KEY_MUST_NOT_APPEAR"},
                        "snippet": "WITHHELD_SNIPPET_MUST_NOT_APPEAR",
                        "metadata": {"hidden": True, "sensitivity": "mundane"},
                    },
                ],
            },
        },
    }
    if blocked == "withheld":
        tool["result"]["data"]["withheld"] = True
    if blocked == "no_store":
        tool["result"]["metadata"] = {"no_store": True}
    if blocked == "failed":
        tool["result"]["error"] = "Search unavailable"
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[tool]
    )
    if blocked == "private_receipt":
        app.state.tool_data_policies[tool["id"]]["destination"]["private"] = True
    response = TestClient(app).post(
        "/chat/continue",
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "server",
            "tools": [tool],
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    text = payload["message"]
    if blocked is None:
        assert "project_notes" in text
        assert "public-doc-7" in text
        assert "The approved project overview is ready." in text
    else:
        assert "project_notes" not in text
        assert "public-doc-7" not in text
        assert "The approved project overview is ready." not in text
    assert "MUST_NOT_APPEAR" not in text
    assert payload["metadata"]["status"] == "partial"
    assert payload["metadata"].get("tool_continuation_final_answer") is not True
    assert payload.get("tools_used") == []
    assert len(calls) == (0 if rounds else (1 if blocked == "failed" else 2))
    assert store.load_conversation("regression-session")[-1]["text"] == text


def test_recall_search_preview_is_bounded_and_requires_a_policy_receipt():
    from app import routes

    event = {
        "name": "recall",
        "status": "invoked",
        "result": {
            "data": {
                "matches": [
                    {
                        "source_ref": {"key": f"note-{index}-" + "x" * 200},
                        "snippet": "unclassified snippet",
                    }
                    for index in range(100)
                ]
            }
        },
    }
    assert routes._recall_search_outcome_excerpt(event) is None
    event["result_data_policy"] = {
        "version": 1,
        "mode": "server",
        "endpoint": "http://127.0.0.1:18000/v1",
        "external": False,
    }
    preview = routes._recall_search_outcome_excerpt(event)
    assert "note-0-" in preview
    assert "note-99-" not in preview
    assert "unclassified snippet" not in preview
    assert len(preview) < 300
    assert "note-0-" not in " ".join(routes._tool_outcome_summary_lines([event]))


def _prepare_chat_runtime(monkeypatch, tmp_path, messages, *, scope_messages=True):
    monkeypatch.setenv("FLOAT_CONV_DIR", str(tmp_path))
    conv_store = importlib.import_module("app.utils.conversation_store")
    importlib.reload(conv_store)

    from app import routes
    from app.base_services import ModelContext
    from app.main import app
    from app.utils import user_settings
    from app.workflow_scope import build_capability_scope

    monkeypatch.setattr(
        user_settings,
        "USER_SETTINGS_PATH",
        tmp_path / "user_settings.json",
        raising=False,
    )
    user_settings.save_settings(
        {
            "approval_level": "all",
            "default_workflow": "default",
            "enabled_workflow_modules": [],
        }
    )
    routes.llm_service.contexts = {"default": ModelContext(system_prompt="")}
    app.state.pending_tools = {}
    app.state.agent_console_state = {"agents": {}, "resources": {}}
    saved_messages = [dict(message) for message in messages]
    receipts = {}
    if scope_messages:
        scope = build_capability_scope(
            workflow="default",
            channel="text",
            modules=[],
            tool_definitions=routes._registered_prompt_tool_definitions(
                app,
                allow_computer_capture=True,
            ),
        )
        for message in saved_messages:
            if message.get("role") not in {"ai", "assistant"} or not message.get("id"):
                continue
            metadata = dict(message.get("metadata") or {})
            metadata.setdefault("capability_scope", scope)
            message["metadata"] = metadata
            receipts[message["id"]] = {
                "continuation_trust": "server",
                "capability_scope": metadata["capability_scope"],
            }
    conv_store.save_conversation("regression-session", saved_messages)
    if receipts:
        conv_store.merge_metadata(
            "regression-session",
            {"server_runtime_receipts": {"messages": receipts}},
        )
    return app, routes, conv_store


def test_listing_outcome_preview_is_bounded_and_marks_omitted_entries():
    from app import routes

    excerpt = routes._file_listing_outcome_excerpt(
        {
            "entries": [
                {"read_path": f"workspace/{index}-" + "x" * 300, "type": "file"}
                for index in range(20)
            ],
            "count": 20,
            "truncated": True,
        }
    )

    assert "workspace/0-" in excerpt
    assert "workspace/19-" not in excerpt
    assert "returned entries" in excerpt
    assert "listing incomplete" in excerpt
    assert len(excerpt) < 800


def test_failed_listing_preserves_error_instead_of_previewing_stale_entries():
    from app import routes

    lines = routes._tool_outcome_summary_lines(
        [
            {
                "name": "list_dir",
                "status": "invoked",
                "result": {
                    "ok": False,
                    "error": "Directory unavailable",
                    "data": {"entries": [{"name": "stale.txt"}], "count": 1},
                },
            }
        ]
    )

    assert "Directory unavailable" in " ".join(lines)
    assert "stale.txt" not in " ".join(lines)


def _record_terminal_tools(app, *, session_id, message_id, tools):
    from app import routes

    registry = getattr(app.state, "pending_tools", None)
    if not isinstance(registry, dict):
        registry = {}
        app.state.pending_tools = registry
    for tool in tools:
        request_id = str(tool.get("id") or tool.get("request_id") or "").strip()
        assert request_id
        registry[request_id] = {
            **dict(tool),
            "id": request_id,
            "session_id": session_id,
            "message_id": message_id,
            "chain_id": message_id,
        }
        if tool.get("name") == "recall" and tool.get("status") == "invoked":
            # These fixtures represent completed, filtered external reads.
            routes._record_tool_data_policy(
                app,
                request_id,
                session_id,
                message_id,
                routes._request_data_destination(app, tool.get("mode") or "api"),
                completed=True,
            )


def _post_recorded_continuation(app, *, json):
    _record_terminal_tools(
        app,
        session_id=json.get("session_id"),
        message_id=json.get("message_id"),
        tools=json.get("tools") or [],
    )
    return TestClient(app).post("/chat/continue", json=json)


@pytest.mark.parametrize("requested_mode", ["server", "api"])
def test_continuation_pins_mode_without_changing_the_shared_default(
    monkeypatch, tmp_path, requested_mode
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Summarize the synthetic note."},
            {"id": "a", "role": "ai", "text": "Reading the note."},
        ],
    )
    monkeypatch.setattr(routes.llm_service, "mode", "local")
    observed = []

    def generate(*args, **kwargs):
        observed.append((kwargs.get("mode"), routes.llm_service.mode))
        return {
            "text": "The synthetic note says hello.",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": requested_mode,
            "model": "inkling-2-mini",
            "tools": [
                {
                    "id": "mode-bound-note",
                    "name": "read_file",
                    "args": {"path": "synthetic-note.txt"},
                    "status": "invoked",
                    "result": {"ok": True, "data": {"text": "hello"}},
                }
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert observed == [(requested_mode, "local")]
    assert routes.llm_service.mode == "local"


@pytest.mark.parametrize(
    ("name", "proposed_name"),
    [("read_file", "read_file"), ("list_dir", "listdir")],
)
def test_equivalent_defaulted_file_failure_retries_once_without_tools(
    monkeypatch, tmp_path, name, proposed_name
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read my workspace note."},
            {"id": "a", "role": "ai", "text": "Looking for the note."},
        ],
    )
    path = "workspace/missing.md"
    saved = {
        "id": "failed-file-step",
        "name": name,
        "args": routes.normalize_tool_args(name, {"path": path}),
        "status": "error",
        "result": {
            "ok": False,
            "error": "Path not found. Use a read_path returned by list_dir.",
        },
    }
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        if len(calls) == 1:
            return {
                "text": "",
                "tools_used": [{"name": proposed_name, "args": {"path": path}}],
                "metadata": {},
            }
        assert context.tools == []
        assert "native_tool_definitions" not in kwargs
        assert "tool_executor" not in kwargs
        evidence = "\n".join(
            str(message.get("content")) for message in context.messages
        )
        assert "Path not found" in evidence
        assert "read_path" in evidence
        return {
            "text": "That path was not found, so its contents are still unavailable.",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [saved],
        },
    )

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    payload = response.json()
    assert payload["tools_used"] == []
    assert payload["metadata"]["retry_without_tools"] is True
    assert payload["metadata"]["status"] == "complete"
    assert (
        store.load_conversation("regression-session")[-1]["text"] == payload["message"]
    )


@pytest.mark.parametrize(
    ("name", "changed_args"),
    [
        ("read_file", {"start_line": 2}),
        ("read_file", {"start_column": 2}),
        ("read_file", {"path": "workspace/other.md"}),
        ("list_dir", {"offset": 5}),
        ("list_dir", {"name_contains": "journal"}),
        ("list_dir", {"recursive": True}),
    ],
)
def test_file_loop_guard_preserves_distinct_page_filter_and_path_requests(
    monkeypatch, tmp_path, name, changed_args
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Find and read the note."},
            {"id": "a", "role": "ai", "text": "Inspecting the workspace."},
        ],
    )
    previous_args = routes.normalize_tool_args(name, {"path": "workspace"})
    next_args = {"path": "workspace", **changed_args}
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs)
        return {
            "text": "",
            "tools_used": [{"name": name, "args": next_args}],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "previous-file-step",
                    "name": name,
                    "args": previous_args,
                    "status": "invoked",
                    "result": {"ok": True, "data": {"text": "Earlier evidence"}},
                }
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert len(calls) == 1
    payload = response.json()
    assert not payload["metadata"].get("tool_result_text_retry")
    proposal = payload["tools_used"][0]
    assert proposal["name"] == name
    assert proposal["status"] == "proposed"
    assert proposal["args"] == routes.normalize_tool_args(name, next_args)


@pytest.mark.parametrize("write_status", ["invoked", "error"])
def test_file_loop_guard_allows_verification_after_file_changing_step(
    monkeypatch, tmp_path, write_status
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Update the note and verify it."},
            {"id": "a", "role": "ai", "text": "Updating the note."},
        ],
    )
    path = "workspace/note.md"
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs)
        proposals = [
            {"name": "read_file", "args": {"path": path}},
            {"name": "read_file", "args": {"path": path}},
        ]
        if write_status == "invoked":
            proposals.append(
                {
                    "name": "write_file",
                    "args": {"path": path, "content": "Updated note"},
                }
            )
        return {
            "text": "",
            "tools_used": proposals,
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "read-before-write",
                    "name": "read_file",
                    "args": routes.normalize_tool_args("read_file", {"path": path}),
                    "status": "invoked",
                    "result": {"text": "Old note"},
                },
                {
                    "id": "write",
                    "name": "write_file",
                    "args": {"path": path, "content": "Updated note"},
                    "status": write_status,
                    "result": {
                        "ok": write_status == "invoked",
                        "message": "Write outcome",
                    },
                },
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert len(calls) == 1
    payload = response.json()
    assert not payload["metadata"].get("tool_result_text_retry")
    assert len(payload["tools_used"]) == 1
    assert payload["tools_used"][0]["name"] == "read_file"
    assert payload["tools_used"][0]["status"] == "proposed"


def test_old_write_does_not_allow_repeating_a_completed_verification_read(
    monkeypatch, tmp_path
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Update and verify the note."},
            {"id": "a", "role": "ai", "text": "Verifying the updated note."},
        ],
    )
    path = "workspace/note.md"
    read_args = routes.normalize_tool_args("read_file", {"path": path})
    events = [
        {
            "id": "before",
            "name": "read_file",
            "args": read_args,
            "status": "invoked",
            "result": {"text": "Old note"},
        },
        {
            "id": "write",
            "name": "write_file",
            "args": {"path": path, "content": "Updated note"},
            "status": "invoked",
            "result": {"ok": True},
        },
        {
            "id": "after",
            "name": "read_file",
            "args": read_args,
            "status": "invoked",
            "result": {"text": "Updated note"},
        },
    ]
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        if len(calls) == 1:
            return {
                "text": "",
                "tools_used": [{"name": "read_file", "args": {"path": path}}],
                "metadata": {},
            }
        assert context.tools == []
        assert "Updated note" in str(context.messages)
        return {
            "text": "The note was updated and verified.",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": events,
        },
    )

    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert response.json()["tools_used"] == []
    assert response.json()["metadata"]["retry_without_tools"] is True
    assert set(app.state.pending_tools) == {"before", "write", "after"}


def test_post_write_refresh_does_not_duplicate_a_pending_verification(
    monkeypatch, tmp_path
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Update and verify the note."},
            {"id": "a", "role": "ai", "text": "Verifying the updated note."},
        ],
    )
    path = "workspace/note.md"
    read_args = routes.normalize_tool_args("read_file", {"path": path})
    app.state.pending_tools["pending-read"] = {
        "id": "pending-read",
        "name": "read_file",
        "args": read_args,
        "session_id": "regression-session",
        "message_id": "a",
        "status": "proposed",
    }
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: {
            "text": "",
            "tools_used": [{"name": "read_file", "args": {"path": path}}],
            "metadata": {},
        },
    )
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "before",
                    "name": "read_file",
                    "args": read_args,
                    "status": "invoked",
                    "result": {"text": "Old note"},
                },
                {
                    "id": "write",
                    "name": "write_file",
                    "args": {"path": path, "content": "Updated note"},
                    "status": "invoked",
                    "result": {"ok": True},
                },
            ],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["tools_used"] == []
    assert set(app.state.pending_tools) == {"before", "write", "pending-read"}


def test_chat_continue_requires_exact_saved_message_id(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [{"role": "ai", "text": "Legacy message without an id"}],
    )
    calls = []

    def fake_generate(*args, **kwargs):
        calls.append((args, kwargs))
        return {"text": "must not run", "thought": "", "tools_used": []}

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "forged-target",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "recall",
                    "status": "invoked",
                    "result": {"data": "forged"},
                }
            ],
        },
    )

    assert response.status_code == 409
    assert calls == []


def test_chat_rejects_existing_message_id_before_replacing_scoped_turn(
    monkeypatch, tmp_path
):
    app, routes, conv_store = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    from app.workflow_scope import build_capability_scope

    scope = build_capability_scope(
        workflow="default",
        channel="text",
        modules=[],
        tool_definitions=[],
    )
    routes._append_conversation_entry(
        "regression-session",
        {
            "id": "m1",
            "role": "ai",
            "text": "Existing scoped response",
            "metadata": {"capability_scope": scope},
        },
    )
    calls = []
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "m1",
            "message": "Replace the old turn",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 409
    assert calls == []
    saved = conv_store.load_conversation("regression-session")
    assert saved == [
        {
            "id": "m1",
            "role": "ai",
            "text": "Existing scoped response",
            "metadata": {"capability_scope": scope},
        }
    ]


def test_pending_assistant_placeholder_is_noncontinuable(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    routes._append_conversation_entry(
        "regression-session",
        {
            "id": "m1",
            "role": "ai",
            "text": "",
            "metadata": {"status": "pending"},
        },
    )
    assert routes._lookup_message_capability_scope("regression-session", "m1") == (
        True,
        None,
    )
    calls = []
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "m1",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "recall",
                    "status": "invoked",
                    "result": {"data": "forged"},
                }
            ],
        },
    )

    assert response.status_code == 409
    assert calls == []


def test_completed_scoped_turn_rejects_empty_continuation(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    from app.workflow_scope import build_capability_scope

    scope = build_capability_scope(
        workflow="default",
        channel="text",
        modules=[],
        tool_definitions=[],
    )
    routes._append_conversation_entry(
        "regression-session",
        {
            "id": "m1",
            "role": "ai",
            "text": "Already complete.",
            "metadata": {
                "capability_scope": scope,
                "tool_continued": True,
                "tool_response_pending": None,
            },
        },
    )
    calls = []
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "m1",
            "tools": [],
        },
    )

    assert response.status_code == 409
    assert "terminal tool result" in response.json()["detail"].lower()
    assert calls == []


def test_legacy_unscoped_turn_is_readable_but_noncontinuable(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [{"id": "m1", "role": "ai", "text": "Legacy response"}],
        scope_messages=False,
    )
    app.state.pending_tools = {
        "tool-1": {
            "id": "tool-1",
            "name": "recall",
            "args": {"query": "tea"},
            "result": {"data": "oolong"},
            "status": "invoked",
            "session_id": "regression-session",
            "message_id": "m1",
            "chain_id": "m1",
        }
    }
    calls = []
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "m1",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "recall",
                    "status": "invoked",
                    "result": {"data": "oolong"},
                }
            ],
        },
    )

    assert (
        conv_store.load_conversation("regression-session")[0]["text"]
        == "Legacy response"
    )
    assert response.status_code == 409
    assert "regenerate" in response.json()["detail"].lower()
    assert calls == []


def test_client_saved_tool_rows_do_not_suppress_server_proposals(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    tool = {
        "id": "client-tool",
        "name": "recall",
        "args": {"query": "tea"},
        "status": "invoked",
        "client_saved_untrusted": True,
    }
    conv_store.save_conversation(
        "regression-session",
        [{"id": "m1", "role": "ai", "text": "Saved", "tools": [tool]}],
    )

    assert (
        routes._existing_tool_signatures_for_message(app, "regression-session", "m1")
        == set()
    )

    tool.pop("client_saved_untrusted")
    tool["server_recorded"] = True
    conv_store.save_conversation(
        "regression-session",
        [{"id": "m1", "role": "ai", "text": "Saved", "tools": [tool]}],
    )
    assert routes._tool_signature("recall", {"query": "tea"}) in (
        routes._existing_tool_signatures_for_message(app, "regression-session", "m1")
    )


def test_concurrent_chat_requests_cannot_claim_same_message_id(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    generation_count = 0

    def fake_generate(*args, **kwargs):
        nonlocal generation_count
        generation_count += 1
        return {
            "text": "One response",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)
    payload = {
        "session_id": "regression-session",
        "message_id": "shared-message",
        "message": "Only run this turn once.",
        "mode": "api",
        "model": "gpt-5.6-sol",
        "use_rag": False,
        "use_text_rag": False,
        "use_vision_rag": False,
    }

    async def send_both():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            return await asyncio.gather(
                client.post("/chat", json=payload),
                client.post("/chat", json=payload),
            )

    responses = asyncio.run(send_both())

    assert sorted(response.status_code for response in responses) == [200, 409]
    assert generation_count == 1
    saved = conv_store.load_conversation("regression-session")
    assert [entry["id"] for entry in saved] == [
        "shared-message:user",
        "shared-message",
    ]


def test_continuation_signatures_canonicalize_aliases_and_add_sha256():
    from app import routes

    legacy = [
        {
            "id": "tool-1",
            "name": "memory.read",
            "status": "invoked",
            "args": {"key": "tea"},
            "result": {"data": "oolong"},
        }
    ]
    canonical = [{**legacy[0], "name": "recall"}]

    assert routes._tool_continue_signature(legacy) == routes._tool_continue_signature(
        canonical
    )
    secure = routes._tool_continue_sha256_signature(legacy)
    assert secure == routes._tool_continue_sha256_signature(canonical)
    assert secure.startswith("sha256:")
    assert len(secure) == len("sha256:") + 64


def test_completed_replay_accepts_legacy_alias_signature_after_upgrade(
    monkeypatch, tmp_path
):
    _, routes, conv_store = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    event = {
        "id": "tool-1",
        "name": "memory.read",
        "status": "invoked",
        "args": {"key": "tea"},
        "result": {"data": "oolong"},
    }
    legacy_payload = routes._normalized_tool_continue_events(
        [event], canonical_names=False
    )
    legacy_signature = routes._fnv1a_signature(
        routes._stable_tool_continue_json(legacy_payload)
    )
    conv_store.save_conversation(
        "regression-session",
        [
            {
                "id": "m1",
                "role": "ai",
                "text": "The tea is oolong.",
                "metadata": {
                    "tool_continued": True,
                    "tool_response_pending": None,
                    "tool_continue_signature": legacy_signature,
                },
            }
        ],
    )

    replay = routes._completed_tool_continuation_replay(
        session_id="regression-session",
        message_id="m1",
        tool_events=[{**event, "name": "recall"}],
        context=routes.llm_service.get_context("regression-session"),
    )

    assert replay is not None
    assert replay.message == "The tea is oolong."


def test_completed_sha256_replay_does_not_accept_different_request_id(
    monkeypatch, tmp_path
):
    _, routes, conv_store = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    event = {
        "id": "tool-1",
        "name": "recall",
        "status": "invoked",
        "args": {"key": "tea"},
        "result": {"data": "oolong"},
    }
    conv_store.save_conversation(
        "regression-session",
        [
            {
                "id": "m1",
                "role": "ai",
                "text": "The tea is oolong.",
                "metadata": {
                    "tool_continued": True,
                    "tool_response_pending": None,
                    "tool_continue_signature_sha256": routes._tool_continue_sha256_signature(
                        [event]
                    ),
                },
            }
        ],
    )

    replay = routes._completed_tool_continuation_replay(
        session_id="regression-session",
        message_id="m1",
        tool_events=[{**event, "id": "tool-2"}],
        context=routes.llm_service.get_context("regression-session"),
    )

    assert replay is None


def test_api_chat_passes_registered_native_tools_without_provider_executor(
    monkeypatch, tmp_path
):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    native_tool = {
        "name": "tool_info",
        "description": "Inspect one live Float tool definition.",
        "parameters": {
            "type": "object",
            "properties": {"tool_name": {"type": "string"}},
            "required": ["tool_name"],
        },
    }
    calls = []

    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )

    def fake_generate(prompt, context=None, **kwargs):
        calls.append({"context": context, "kwargs": dict(kwargs)})
        return {
            "text": "Checked the live tool definition.",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "assistant-api-1",
            "message": "Check the live read_file tool documentation.",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["kwargs"]["native_tool_definitions"] == [native_tool]
    assert "tool_executor" not in calls[0]["kwargs"]
    system_prompt = calls[0]["context"].system_prompt
    assert "**available tools this turn (brief):" not in system_prompt
    assert "Tool call syntax for this turn:" not in system_prompt
    assert '{"tool":"<exact_tool_name>"' not in system_prompt
    assert "<|channel|>commentary to=" not in system_prompt


@pytest.mark.parametrize("tools_disabled", [False, True])
def test_initial_chat_explains_round_budget_only_when_tools_are_allowed(
    monkeypatch, tmp_path, tools_disabled
):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    monkeypatch.setitem(app.state.config, "tool_continuation_round_limit", 3)
    contexts = []

    def generate(prompt, *, context, **kwargs):
        contexts.append(context)
        return {"text": "Ready.", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "budget-start",
            "mode": "api",
            "message": (
                "No tools. Explain simply."
                if tools_disabled
                else "Find my saved notes."
            ),
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )
    assert response.status_code == 200, response.text
    budgets = [
        m["content"]
        for m in contexts[0].messages
        if (m.get("metadata") or {}).get("turn_message_key") == "tool_budget"
    ]
    assert bool(budgets) is not tools_disabled
    if budgets:
        assert len(budgets) == 1
        assert "at most 3 tool-result follow-up rounds" in budgets[0]
        assert "Round 3 is reserved for a final answer" in budgets[0]


@pytest.mark.parametrize("previous_rounds", [0, 7, 10, 11])
def test_continuation_reports_current_and_remaining_round_budget(
    monkeypatch, tmp_path, previous_rounds
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read my notes."},
            {
                "id": "a",
                "role": "ai",
                "text": "Reading.",
                "metadata": {"tool_continuation_rounds": previous_rounds},
            },
        ],
    )
    monkeypatch.setitem(app.state.config, "tool_continuation_round_limit", 12)
    contexts = []

    def generate(prompt, *, context, **kwargs):
        contexts.append(context)
        return {"text": "The note is available.", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "r",
                    "name": "read_file",
                    "args": {"path": "note.md"},
                    "status": "invoked",
                    "result": {"text": "A note"},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    text = "\n".join(str(m.get("content") or "") for m in contexts[0].messages)
    assert f"Tool follow-up round {previous_rounds + 1} of 12" in text
    assert (
        f"{11 - previous_rounds} further tool-result follow-up round(s) remain" in text
    )
    metadata = response.json()["metadata"]
    assert metadata["tool_continuation_round_limit"] == 12
    assert metadata["tool_continuation_rounds_remaining"] == 11 - previous_rounds


def test_new_user_turn_starts_fresh_tool_budget_after_previous_near_limit(
    monkeypatch, tmp_path
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "old:user", "role": "user", "text": "Previous task."},
            {
                "id": "old",
                "role": "ai",
                "text": "Previous answer.",
                "metadata": {
                    "status": "complete",
                    "tool_continuation_rounds": 11,
                    "tool_continuation_attempt": 11,
                    "tool_continued": True,
                },
            },
        ],
    )
    contexts = []

    def generate(prompt, *, context, **kwargs):
        contexts.append(context)
        return {
            "text": "The new task has its own answer.",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "fresh",
            "mode": "api",
            "message": "Now read the new note.",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )
    assert response.status_code == 200, response.text
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "fresh",
            "mode": "api",
            "tools": [
                {
                    "id": "fresh-read",
                    "name": "read_file",
                    "args": {"path": "new.md"},
                    "status": "invoked",
                    "result": {"text": "New note"},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["metadata"]["tool_continuation_rounds"] == 1
    assert response.json()["metadata"]["tool_continuation_attempt"] == 1
    assert response.json()["metadata"]["tool_continuation_rounds_remaining"] == 11
    saved = store.load_conversation("regression-session")
    assert (
        next(m for m in saved if m["id"] == "old")["metadata"][
            "tool_continuation_rounds"
        ]
        == 11
    )
    assert "Tool follow-up round 1 of 12" in "\n".join(
        str(m.get("content") or "") for m in contexts[-1].messages
    )


def test_provider_native_tool_names_are_valid_and_reversible():
    from app import routes

    definitions = [
        {
            "name": "read_file",
            "description": "Read a file.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "memory.save",
            "description": "Save a durable memory record.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "memory.read",
            "description": "Compatibility alias for recall.",
            "parameters": {"type": "object", "properties": {}},
        },
    ]

    prepared, canonical_by_provider = routes._provider_native_tool_definitions(
        definitions
    )

    assert prepared[0] == definitions[0]
    provider_name = prepared[1]["name"]
    assert provider_name == "memory_save"
    assert routes._PROVIDER_FUNCTION_NAME_RE.fullmatch(provider_name)
    assert len(provider_name) <= routes._PROVIDER_FUNCTION_NAME_MAX_LENGTH
    assert canonical_by_provider == {provider_name: "memory.save"}
    assert prepared[1]["description"] == definitions[1]["description"]
    assert prepared[2]["name"] == "recall"
    assert prepared[2]["name"] != definitions[2]["name"]


def test_provider_native_tool_names_hash_only_on_readable_slug_collision():
    from app import routes

    definitions = [
        {
            "name": "graph.update",
            "description": "Update the graph through the canonical dotted handle.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "graph_update",
            "description": "A distinct tool already using the readable safe name.",
            "parameters": {"type": "object", "properties": {}},
        },
    ]

    prepared, canonical_by_provider = routes._provider_native_tool_definitions(
        definitions
    )

    dotted_provider_name = prepared[0]["name"]
    assert dotted_provider_name.startswith("graph_update_")
    assert dotted_provider_name != "graph_update"
    assert prepared[1]["name"] == "graph_update"
    assert canonical_by_provider == {dotted_provider_name: "graph.update"}


def test_model_catalog_hides_compatibility_aliases_without_duplicate_entries():
    from app import routes
    from app.tool_specs import get_tool_specs
    from app.tools import BUILTIN_TOOLS

    advertised = routes._merge_prompt_tool_definitions(
        get_tool_specs(list(BUILTIN_TOOLS))
    )
    names = [routes._tool_definition_name(tool) for tool in advertised]
    descriptions = [tool["description"] for tool in advertised]
    provider_tools, canonical_by_provider = routes._provider_native_tool_definitions(
        advertised
    )
    provider_names = [routes._tool_definition_name(tool) for tool in provider_tools]
    provider_descriptions = [tool["description"] for tool in provider_tools]

    assert set(routes._UNADVERTISED_MODEL_TOOL_ALIASES).isdisjoint(names)
    assert {"remember", "help", "create_task", "computer.navigate"}.issubset(names)
    assert len(names) == len(set(names))
    assert len(descriptions) == len(set(descriptions))
    assert len(provider_names) == len(set(provider_names))
    assert len(provider_descriptions) == len(set(provider_descriptions))
    assert canonical_by_provider["computer_navigate"] == "computer.navigate"


def test_api_chat_restores_dotted_tool_name_after_provider_call(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    native_tool = {
        "name": "graph.update",
        "description": "Update a structured knowledge graph.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    }
    calls = []

    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )

    def fake_generate(prompt, context=None, **kwargs):
        calls.append({"context": context, "kwargs": dict(kwargs)})
        provider_name = kwargs["native_tool_definitions"][0]["name"]
        return {
            "text": "[[tool_call:0]]",
            "thought": "",
            "tools_used": [
                {
                    "name": provider_name,
                    "args": {"key": "transport-test", "value": "safe"},
                }
            ],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "assistant-api-dotted-1",
            "message": "Save a structured memory record.",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 200
    provider_name = calls[0]["kwargs"]["native_tool_definitions"][0]["name"]
    assert provider_name == "graph_update"
    assert routes._PROVIDER_FUNCTION_NAME_RE.fullmatch(provider_name)
    assert response.json()["tools_used"][0]["name"] == "graph.update"


def test_force_tool_review_prevents_initial_auto_decision(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    from app.utils import user_settings

    user_settings.save_settings(
        {
            "approval_level": "auto",
            "default_workflow": "default",
            "enabled_workflow_modules": [],
        }
    )
    decision_calls = []

    async def fake_decide(*args, **kwargs):
        decision_calls.append((args, kwargs))
        return {"status": "invoked", "result": {"ok": True}}

    monkeypatch.setattr(routes, "decide_tool", fake_decide)

    def fake_generate(prompt, context=None, **kwargs):
        assert "tool_executor" not in kwargs
        return {
            "text": "[[tool_call:0]]",
            "thought": "",
            "tools_used": [
                {
                    "name": "read_file",
                    "args": {"path": "workspace/note.txt"},
                }
            ],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "assistant-force-review-1",
            "message": "Read workspace/note.txt.",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "force_tool_review": True,
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 200
    proposal = response.json()["tools_used"][0]
    assert proposal["status"] == "proposed"
    assert proposal.get("approval") != "auto"
    assert decision_calls == []
    assert app.state.pending_tools[proposal["id"]]["server_auto_decide"] is False


def test_api_chat_continue_keeps_native_tools_without_provider_executor(
    monkeypatch, tmp_path
):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Inspect read_file."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool_info.",
            },
        ],
    )
    native_tool = {
        "name": "read_file",
        "description": "Read a workspace file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
    calls = []

    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )

    def fake_generate(prompt, context=None, **kwargs):
        calls.append({"context": context, "kwargs": dict(kwargs)})
        return {
            "text": "The required input is path.",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "tool_info",
                    "args": {"tool_name": "read_file"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"required": ["path"]},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["kwargs"]["native_tool_definitions"] == [native_tool]
    assert "tool_executor" not in calls[0]["kwargs"]
    system_prompt = calls[0]["context"].system_prompt
    assert "**available tools this turn (brief):" not in system_prompt
    assert "Tool call syntax for this turn:" not in system_prompt
    assert '{"tool":"<exact_tool_name>"' not in system_prompt
    assert "<|channel|>commentary to=" not in system_prompt


def test_force_tool_review_prevents_continuation_auto_decision(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read then save a note."},
            {"id": "assistant-1", "role": "ai", "text": "Read the source note."},
        ],
    )
    from app.utils import user_settings

    user_settings.save_settings(
        {
            "approval_level": "auto",
            "default_workflow": "default",
            "enabled_workflow_modules": [],
        }
    )
    decision_calls = []

    async def fake_decide(*args, **kwargs):
        decision_calls.append((args, kwargs))
        return {"status": "invoked", "result": {"ok": True}}

    monkeypatch.setattr(routes, "decide_tool", fake_decide)

    def fake_generate(prompt, context=None, **kwargs):
        assert "tool_executor" not in kwargs
        return {
            "text": "[[tool_call:0]]",
            "thought": "",
            "tools_used": [
                {
                    "name": "write_file",
                    "args": {
                        "path": "workspace/note-copy.txt",
                        "content": "copied note",
                    },
                }
            ],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "force_tool_review": True,
            "tools": [
                {
                    "id": "tool-read-1",
                    "name": "read_file",
                    "args": {"path": "workspace/note.txt"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"text": "copied note"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    proposal = response.json()["tools_used"][0]
    assert proposal["name"] == "write_file"
    assert proposal["status"] == "proposed"
    assert proposal.get("approval") != "auto"
    assert decision_calls == []
    assert app.state.pending_tools[proposal["id"]]["server_auto_decide"] is False


def test_post_discovery_retry_keeps_preferred_provider_tool_name(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {
                "id": "assistant-1:user",
                "role": "user",
                "text": "Save this in my food diary.",
            },
            {"id": "assistant-1", "role": "ai", "text": "[[tool_call:0]]"},
        ],
    )
    native_tool = {
        "name": "remember",
        "description": "Save a structured memory record.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["key", "value"],
        },
    }
    calls = []

    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )

    def fake_generate(prompt, context=None, **kwargs):
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return {
                "text": "I found the memory schema.",
                "thought": "",
                "tools_used": [
                    {
                        "name": "help",
                        "status": "invoked",
                        "args": {"tool_name": "remember"},
                        "result": {"status": "invoked", "ok": True},
                    }
                ],
                "metadata": {},
            }
        provider_name = kwargs["native_tool_definitions"][0]["name"]
        assert provider_name == "remember"
        return {
            "text": "[[tool_call:0]]",
            "thought": "",
            "tools_used": [
                {
                    "name": provider_name,
                    "args": {"key": "food_diary", "value": "noodles"},
                }
            ],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "model": "gpt-5.6-sol",
            "tools": [
                {
                    "id": "help-1",
                    "name": "help",
                    "args": {"tool_name": "remember"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"tools": [{"name": "remember"}]},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(calls) == 2
    proposal = response.json()["tools_used"][0]
    assert proposal["name"] == "remember"
    assert proposal["status"] == "proposed"
    assert response.json()["metadata"]["post_discovery_persistence_retry"] is True


def test_tinker_repeat_retry_strips_native_tools_and_executor(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read my profile."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file.",
            },
        ],
    )
    tool_args = {"path": "workspace/imports/profile.md"}
    native_tool = {
        "name": "read_file",
        "description": "Read a local workspace file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
    executor = object()
    calls = []

    monkeypatch.setattr(
        routes,
        "_resolve_provider_inference_target_or_none",
        lambda *args, **kwargs: {
            "provider": "tinker",
            "model": "tinker://run:test/sampler_weights/inkling",
            "base_url": "https://tinker.example.test/oai/api/v1",
            "api_token": "test-token",
            "runtime": {},
        },
    )
    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )
    # Exercise the retry sanitizer with both tool-bearing kwargs. Tinker supplies
    # native definitions naturally; the executor represents an API-style caller
    # reaching the same retry path.
    monkeypatch.setattr(
        routes,
        "_reasoning_generation_kwargs",
        lambda *args, **kwargs: {"tool_executor": executor},
    )

    def fake_generate(prompt, context=None, **kwargs):
        calls.append({"context": context, "kwargs": dict(kwargs)})
        return {
            "text": "",
            "thought": "",
            "tools_used": [{"name": "read_file", "args": dict(tool_args)}],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "local",
            "model": "tinker://run:test/sampler_weights/inkling",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "read_file",
                    "args": tool_args,
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"text": "Profile details"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(calls) == 2
    assert calls[0]["kwargs"]["native_tool_definitions"] == [native_tool]
    assert calls[0]["kwargs"]["tool_executor"] is executor
    assert calls[1]["context"].tools == []
    assert "native_tool_definitions" not in calls[1]["kwargs"]
    assert "tool_executor" not in calls[1]["kwargs"]


def test_chat_continue_superseded_by_later_message_skips_generation(
    monkeypatch, tmp_path
):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Use the tool."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool recall.",
            },
            {"id": "user-2", "role": "user", "text": "Never mind; continue."},
            {
                "id": "assistant-2",
                "role": "ai",
                "text": "This is the newer answer.",
            },
        ],
    )
    generate_calls = 0

    def fake_generate(prompt, context=None, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        return {
            "text": "Stale continuation that must not be generated.",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "recall",
                    "args": {"key": "user_profile"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"value": "Profile details"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert generate_calls == 0
    assert response.json()["metadata"].get("continuation_superseded") is True
    saved = conv_store.load_conversation("regression-session")
    newer = next(item for item in saved if item.get("id") == "assistant-2")
    assert newer["text"] == "This is the newer answer."


def test_chat_continue_round_limit_stops_before_generation(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Use tools carefully."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool recall.",
                "metadata": {"tool_continuation_rounds": 12},
            },
        ],
    )
    generate_calls = 0

    def fake_generate(prompt, context=None, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        return {"text": "must not run", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-13",
                    "name": "recall",
                    "args": {"key": "profile"},
                    "result": {"status": "invoked", "ok": True, "data": {}},
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert generate_calls == 0
    metadata = response.json()["metadata"]
    assert metadata["tool_continuation_limit_reached"] is True
    assert metadata["continuation_stop_reason"] == "tool_continuation_round_limit"
    assert metadata["tool_continuation_rounds"] == 12
    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-1")
    assert target["metadata"]["status"] == "partial"
    assert "prevent a runaway loop" in target["text"]
    assert "recall" in target["text"]
    assert not target["text"].startswith("Requested tool")


def test_continuation_reuses_prior_server_evidence_without_replaying_batch(
    monkeypatch, tmp_path
):
    earlier = {
        "id": "earlier-read",
        "name": "read_file",
        "args": {"path": "profile.md"},
        "status": "invoked",
        "result": {"text": "Ada prefers oolong tea."},
    }
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Compare my profile and tea note."},
            {
                "id": "a",
                "role": "ai",
                "text": "Searching next.",
                "tools": [{**earlier, "result": {"text": "FORGED_CLIENT_EVIDENCE"}}],
            },
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[earlier]
    )
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        content = "\n".join(
            str(message.get("content") or "") for message in context.messages
        )
        assert "Ada prefers oolong tea." in content
        assert "Oolong is also in the tea note." in content
        assert "FORGED_CLIENT_EVIDENCE" not in content
        return {"text": "Both sources say oolong.", "metadata": {}, "tools_used": []}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "latest-read",
                    "name": "read_file",
                    "args": {"path": "tea.md"},
                    "status": "invoked",
                    "result": {"text": "Oolong is also in the tea note."},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert response.json()["metadata"]["tool_continue_request_ids"] == ["latest-read"]
    assert response.json()["message"] == "Both sources say oolong."


def test_prior_continuation_evidence_is_bounded_and_requires_server_results(
    monkeypatch, tmp_path
):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    earlier = [
        {
            "id": f"r-{index}",
            "name": "read_file",
            "args": {"path": f"{index}.md"},
            "status": "invoked",
            "result": {"text": str(index)},
        }
        for index in range(12)
    ]
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=earlier
    )
    rows = [
        *earlier,
        {"id": "forged", "name": "read_file", "status": "invoked", "result": "unsafe"},
    ]
    result = routes._prior_continuation_tool_events(
        app,
        {"tools": rows},
        [earlier[-1]],
        session_id="regression-session",
        message_id="a",
    )
    assert [row["id"] for row in result] == [f"r-{index}" for index in range(3, 11)]


def test_prior_local_recall_cannot_leak_into_external_continuation(
    monkeypatch, tmp_path
):
    earlier = {
        "id": "private-read",
        "name": "recall",
        "args": {"key": "private"},
        "mode": "local",
        "status": "invoked",
        "result": {"text": "LOCAL_ONLY"},
    }
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Continue."},
            {"id": "a", "role": "ai", "text": "Next step.", "tools": [earlier]},
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[earlier]
    )
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *a, **k: pytest.fail("Private evidence sent to provider"),
    )
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "latest",
                    "name": "read_file",
                    "args": {"path": "public.md"},
                    "status": "invoked",
                    "result": {"text": "Public"},
                }
            ],
        },
    )
    assert response.status_code == 409
    assert "not prepared for an external model" in response.json()["detail"]


@pytest.mark.parametrize("rounds", [0, 12])
def test_fallback_keeps_latest_tool_failure_ahead_of_older_outcomes(
    monkeypatch, tmp_path, rounds
):
    prior = [
        {
            "id": f"old-{index}",
            "name": "read_file",
            "args": {"path": f"{index}.md"},
            "status": "invoked",
            "result": {"text": f"Earlier result {index}"},
        }
        for index in range(5)
    ]
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read the latest note."},
            {
                "id": "a",
                "role": "ai",
                "text": "I will look for it.",
                "tools": prior,
                "metadata": {"tool_continuation_rounds": rounds},
            },
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=prior
    )
    calls = []

    def generate(*args, **kwargs):
        calls.append(True)
        return {"text": "", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "latest",
                    "name": "read_file",
                    "args": {"path": "latest.md"},
                    "status": "error",
                    "result": {"error": "LATEST_FILE_NOT_FOUND"},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert "LATEST_FILE_NOT_FOUND" in response.json()["message"]
    assert response.json()["metadata"]["status"] == "partial"
    assert len(calls) == (2 if rounds == 0 else 0)


@pytest.mark.parametrize("proposes_again", [False, True])
def test_last_tool_round_synthesizes_once_without_executing_more_tools(
    monkeypatch, tmp_path, proposes_again
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read my profile."},
            {
                "id": "a",
                "role": "ai",
                "text": "I will keep searching.",
                "metadata": {"tool_continuation_rounds": 11},
            },
        ],
    )
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        assert context.tools == []
        assert "native_tool_definitions" not in kwargs
        assert "tool_executor" not in kwargs
        content = "\n".join(
            str(message.get("content") or "") for message in context.messages
        )
        assert "final tool-continuation round" in content
        assert "Ada is an engineer." in content
        return {
            "text": "[[tool_call:0]]" if proposes_again else "Ada is an engineer.",
            "tools_used": (
                [{"name": "remember", "args": {"key": "duplicate", "value": "Ada"}}]
                if proposes_again
                else []
            ),
            "metadata": {"finish_reason": "tool_calls" if proposes_again else "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    monkeypatch.setattr(
        routes,
        "_register_tool_proposals",
        lambda *a, **k: pytest.fail("Final round dispatched tools"),
    )
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "read",
                    "name": "read_file",
                    "args": {"path": "profile.md"},
                    "status": "invoked",
                    "result": {"text": "Ada is an engineer."},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    payload = response.json()
    assert payload["tools_used"] == []
    assert payload["metadata"]["tool_continuation_final_answer"] is True
    assert payload["metadata"]["tool_continuation_rounds"] == 12
    assert "Ada is an engineer." in payload["message"]
    assert payload["metadata"]["status"] == (
        "partial" if proposes_again else "complete"
    )
    assert (
        store.load_conversation("regression-session")[-1]["text"] == payload["message"]
    )


@pytest.mark.parametrize("first_batch", ["earlier", "latest", "full_chain"])
@pytest.mark.parametrize(
    ("previous_rounds", "legacy_receipt"), [(11, False), (2, False), (2, True)]
)
def test_completed_final_answer_survives_queued_batch_variants(
    monkeypatch, tmp_path, first_batch, previous_rounds, legacy_receipt
):
    tools = [
        {
            "id": f"read-{index}",
            "name": "read_file",
            "args": {"path": f"workspace/note-{index}.md"},
            "status": "invoked",
            "result": {"text": f"Verified note {index}."},
        }
        for index in range(3)
    ]
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Summarize my three notes."},
            {
                "id": "a",
                "role": "ai",
                "text": "Reading the notes.",
                "tools": tools,
                "metadata": {"tool_continuation_rounds": previous_rounds},
            },
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=tools
    )
    # An obsolete receipt is not part of the active saved tool chain after regeneration.
    _record_terminal_tools(
        app,
        session_id="regression-session",
        message_id="a",
        tools=[{**tools[0], "id": "obsolete-regenerated-read"}],
    )
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        if previous_rounds == 11:
            assert context.tools == []
            assert "tool_executor" not in kwargs
        else:
            assert not any(
                (message.get("metadata") or {}).get("turn_message_key")
                == "tool_round_final_answer"
                for message in context.messages
            )
        content = "\n".join(
            message.get("content") or "" for message in context.messages
        )
        for index in range(3):
            assert f"Verified note {index}." in content
        return {
            "text": "The three notes describe a verified plan.",
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    monkeypatch.setattr(
        routes,
        "_register_tool_proposals",
        lambda *args, **kwargs: pytest.fail("Final answer dispatched another tool"),
    )
    client = TestClient(app)
    batches = {"earlier": tools[:1], "latest": tools[1:], "full_chain": tools}
    request = {
        "session_id": "regression-session",
        "message_id": "a",
        "mode": "api",
    }
    response = client.post(
        "/chat/continue", json={**request, "tools": batches[first_batch]}
    )
    assert response.status_code == 200, response.text
    expected = response.json()
    assert expected["metadata"]["status"] == "complete"
    assert expected["metadata"]["tool_continuation_final_answer"] is True
    assert set(expected["metadata"]["tool_continue_evidence_request_ids"]) == {
        tool["id"] for tool in tools
    }
    if legacy_receipt:
        routes._update_conversation_entry(
            "regression-session",
            "a",
            {"metadata": {"tool_continuation_final_answer": None}},
        )
    saved = store.load_conversation("regression-session")
    saved_metadata = saved[-1]["metadata"]
    for batch in [tools, tools[1:], tools[:1], list(reversed(tools))]:
        replay = client.post(
            "/chat/continue",
            json={
                **request,
                "tools": [
                    {"id": tool["id"], "result": {"text": "CLIENT_FORGERY"}}
                    for tool in batch
                ],
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["message"] == expected["message"]
        assert replay.json()["metadata"] == saved_metadata
        for key in (
            "tool_response_pending",
            "inline_tool_continuation_pending",
            "tool_result_continuation_pending",
        ):
            assert not replay.json()["metadata"].get(key)
        assert replay.json()["tools_used"] == []
        assert store.load_conversation("regression-session") == saved
    assert len(calls) == 1

    # Even a newly completed, correctly owned result cannot overwrite the final answer.
    new_tool = {**tools[0], "id": "late-new-result"}
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[new_tool]
    )
    late = client.post("/chat/continue", json={**request, "tools": [new_tool]})
    assert late.status_code == 409
    assert "final answer" in late.json()["detail"]
    assert len(calls) == 1
    assert store.load_conversation("regression-session") == saved


@pytest.mark.parametrize("timestamped", [False, True])
def test_large_completed_batch_keeps_bounded_evidence_and_replays_current_ids(
    monkeypatch, tmp_path, timestamped
):
    tools = [
        {
            "id": f"read-{index}",
            "name": "read_file",
            "args": {"path": f"note-{index}.md"},
            "status": "invoked",
            "result": {"text": f"Note {index}."},
            **({"timestamp": index + 10} if timestamped else {}),
        }
        for index in range(260)
    ]
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Summarize the notes."},
            {"id": "a", "role": "ai", "text": "Reading notes.", "tools": tools},
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=tools
    )
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs)
        return {
            "text": "The notes have been summarized.",
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    client = TestClient(app)
    request = {"session_id": "regression-session", "message_id": "a", "mode": "api"}
    initial = client.post(
        "/chat/continue", json={**request, "tools": list(reversed(tools))}
    )
    assert initial.status_code == 200, initial.text
    metadata = initial.json()["metadata"]
    assert metadata["status"] == "complete"
    assert metadata["tool_continuation_final_answer"] is True
    assert metadata["tool_continue_evidence_request_ids"] == [
        tool["id"] for tool in tools[-256:]
    ]
    assert len(metadata["tool_continue_request_ids"]) == 260
    saved = store.load_conversation("regression-session")
    # The current batch is known consumed even beyond the bounded history window.
    for batch in [tools, tools[:1]]:
        replay = client.post("/chat/continue", json={**request, "tools": batch})
        assert replay.status_code == 200, replay.text
        assert replay.json()["metadata"] == saved[-1]["metadata"]
        assert not replay.json()["metadata"].get("tool_response_pending")
        assert replay.json()["message"] == initial.json()["message"]
    assert len(calls) == 1
    assert store.load_conversation("regression-session") == saved


def test_large_history_tracks_late_completions_in_the_same_bounded_order(
    monkeypatch, tmp_path
):
    pending = [
        {
            "id": f"late-{index}",
            "name": "read_file",
            "args": {"path": f"late-{index}.md"},
            "status": "proposed",
            "timestamp": index + 1,
        }
        for index in range(2)
    ]
    completed = [
        {
            "id": f"read-{index}",
            "name": "read_file",
            "args": {"path": f"note-{index}.md"},
            "status": "invoked",
            "result": {"text": f"Note {index}."},
            "timestamp": index + 10,
        }
        for index in range(260)
    ]
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Summarize all notes."},
            {
                "id": "a",
                "role": "ai",
                "text": "Reading notes.",
                "tools": [*pending, *completed],
            },
        ],
    )
    _record_terminal_tools(
        app,
        session_id="regression-session",
        message_id="a",
        tools=[*pending, *completed],
    )
    calls = []

    def generate(*args, **kwargs):
        calls.append(kwargs)
        return {
            "text": f"Verified notes, batch {len(calls)}.",
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    client = TestClient(app)
    request = {"session_id": "regression-session", "message_id": "a", "mode": "api"}
    initial = client.post(
        "/chat/continue", json={**request, "tools": list(reversed(completed))}
    )
    assert initial.status_code == 200, initial.text
    assert initial.json()["metadata"]["status"] == "pending"
    assert initial.json()["metadata"]["tool_continue_evidence_request_ids"] == [
        tool["id"] for tool in completed[-256:]
    ]

    for index, tool in enumerate(pending):
        terminal = {
            **tool,
            "status": "invoked",
            "result": {"text": f"Late note {index}."},
        }
        _record_terminal_tools(
            app,
            session_id="regression-session",
            message_id="a",
            tools=[terminal],
        )
        # Real completion updates the old row in place, refreshing its timestamp.
        routes._append_tool_event_to_conversation(
            "regression-session",
            "a",
            tool["name"],
            tool["args"],
            terminal["result"],
            "invoked",
            request_id=tool["id"],
        )
        response = client.post("/chat/continue", json={**request, "tools": [terminal]})
        assert response.status_code == 200, response.text
        metadata = response.json()["metadata"]
        assert metadata["status"] == ("pending" if index == 0 else "complete")
        assert metadata["tool_continuation_final_answer"] is (index == 1)
        assert metadata["tool_continue_evidence_request_ids"] == [
            *[item["id"] for item in completed[5 + index :]],
            *[item["id"] for item in pending[: index + 1]],
        ]
        assert len(metadata["tool_continue_evidence_request_ids"]) == 256
    assert len(calls) == 3
    saved = store.load_conversation("regression-session")
    assert [tool["id"] for tool in saved[-1]["tools"][:2]] == [
        tool["id"] for tool in pending
    ]
    assert saved[-1]["metadata"]["tool_continuation_final_answer"] is True


@pytest.mark.parametrize("complete_during_generation", [False, True])
def test_subset_answer_waits_for_other_pending_tools_before_becoming_final(
    monkeypatch, tmp_path, complete_during_generation
):
    first = {
        "id": "first-read",
        "name": "read_file",
        "args": {"path": "first.md"},
        "status": "invoked",
        "result": {"text": "First verified note"},
    }
    second = {
        "id": "second-read",
        "name": "read_file",
        "args": {"path": "second.md"},
        "status": "proposed",
    }
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Summarize both notes."},
            {
                "id": "a",
                "role": "ai",
                "text": "Reading both notes.",
                "tools": [first, second],
            },
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[first, second]
    )
    calls = []
    completed = {
        **second,
        "status": "invoked",
        "result": {"text": "Second verified note"},
    }

    def generate(*args, **kwargs):
        calls.append(kwargs)
        if complete_during_generation and len(calls) == 1:
            # A parallel tool may finish after this generation captured its evidence.
            _record_terminal_tools(
                app, session_id="regression-session", message_id="a", tools=[completed]
            )
            routes._update_conversation_entry(
                "regression-session", "a", {"tools": [first, completed]}
            )
        return {
            "text": (
                "The first note is verified."
                if len(calls) == 1
                else "Both notes are verified."
            ),
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    client = TestClient(app)
    request = {"session_id": "regression-session", "message_id": "a", "mode": "api"}
    initial = client.post("/chat/continue", json={**request, "tools": [first]})
    assert initial.status_code == 200, initial.text
    assert initial.json()["metadata"]["status"] == "pending"
    assert initial.json()["metadata"]["tool_continuation_final_answer"] is False
    assert initial.json()["metadata"]["tool_response_pending"] is True

    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[completed]
    )
    final = client.post("/chat/continue", json={**request, "tools": [completed]})
    assert final.status_code == 200, final.text
    assert final.json()["metadata"]["status"] == "complete"
    assert final.json()["metadata"]["tool_continuation_final_answer"] is True
    assert final.json()["message"] == "Both notes are verified."
    saved = store.load_conversation("regression-session")
    replay = client.post("/chat/continue", json={**request, "tools": [first]})
    assert replay.status_code == 200, replay.text
    assert replay.json()["message"] == final.json()["message"]
    assert store.load_conversation("regression-session") == saved
    assert len(calls) == 2


@pytest.mark.parametrize(
    "not_final",
    [
        {"error": "provider failed"},
        {"empty_response": True},
        {"unresolved_tool_loop": True},
        {"output_truncated": True},
        {"tool_result_text_retry_failed": True},
        {"tool_response_pending": True},
        {"tool_continuation_final_answer": False},
        {"finish_reason": "tool_calls"},
    ],
)
def test_legacy_complete_status_alone_does_not_seal_an_unfinished_answer(
    monkeypatch, tmp_path, not_final
):
    tool = {
        "id": "read",
        "name": "read_file",
        "args": {"path": "note.md"},
        "status": "invoked",
        "result": {"text": "The note"},
    }
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read the note."},
            {
                "id": "a",
                "role": "ai",
                "text": "Unfinished answer.",
                "tools": [tool],
                "metadata": {
                    "status": "complete",
                    "tool_continued": True,
                    "tool_continuation_rounds": 12,
                    "tool_continue_evidence_request_ids": ["read"],
                    **not_final,
                },
            },
        ],
    )
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: pytest.fail("A capped turn generated"),
    )
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [tool],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["metadata"]["status"] == "partial"
    assert (
        response.json()["metadata"]["continuation_stop_reason"]
        == "tool_continuation_round_limit"
    )


@pytest.mark.parametrize("newer_turn", [False, True])
def test_final_answer_replay_preserves_failure_and_supersession_boundaries(
    monkeypatch, tmp_path, newer_turn
):
    tools = [
        {
            "id": f"read-{index}",
            "name": "read_file",
            "args": {"path": f"workspace/note-{index}.md"},
            "status": "invoked",
            "result": {"text": f"Verified note {index}."},
        }
        for index in range(2)
    ]
    messages = [
        {"id": "u", "role": "user", "text": "Read my notes."},
        {
            "id": "a",
            "role": "ai",
            "text": (
                "The saved answer." if newer_turn else "The answer was unavailable."
            ),
            "tools": tools,
            "metadata": {
                "status": "complete" if newer_turn else "partial",
                "tool_continued": True,
                "tool_continuation_final_answer": True,
                "tool_continuation_rounds": 12,
                "tool_continue_request_ids": [tools[0]["id"]],
                "tool_continue_evidence_request_ids": [tool["id"] for tool in tools],
            },
        },
    ]
    if newer_turn:
        messages.append({"id": "u2", "role": "user", "text": "A newer question."})
    app, routes, store = _prepare_chat_runtime(monkeypatch, tmp_path, messages)
    saved_before = store.load_conversation("regression-session")
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kwargs: pytest.fail("Stopped turn generated another answer"),
    )
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": tools,
        },
    )
    if newer_turn:
        assert response.status_code == 409
        assert "final answer" in response.json()["detail"]
        assert store.load_conversation("regression-session") == saved_before
        return
    assert response.status_code == 200, response.text
    metadata = response.json()["metadata"]
    assert metadata["status"] == "partial"
    assert metadata["continuation_stop_reason"] == "tool_continuation_round_limit"


@pytest.mark.parametrize("retry_succeeds", [False, True])
def test_thought_only_tool_answer_recovers_or_keeps_truthful_partial(
    monkeypatch, tmp_path, retry_succeeds
):
    empty_metadata = {
        "empty_response": True,
        "empty_response_reason": "thought_only",
        "category": "empty_response",
    }
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read my profile."},
            {
                "id": "a",
                "role": "ai",
                "text": "Requested tool read_file.",
                "metadata": empty_metadata,
            },
        ],
    )
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        if retry_succeeds and len(calls) == 2:
            return {"text": "Ada is an engineer.", "tools_used": [], "metadata": {}}
        return {
            "text": routes._THOUGHT_ONLY_EMPTY_RESPONSE_TEXT,
            "thought": "I should answer.",
            "tools_used": [],
            "metadata": dict(empty_metadata),
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [
                {
                    "id": "read",
                    "name": "read_file",
                    "args": {"path": "profile.md"},
                    "status": "invoked",
                    "result": {"text": "Ada is an engineer."},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    payload = response.json()
    assert payload["metadata"]["status"] == (
        "complete" if retry_succeeds else "partial"
    )
    assert "Ada is an engineer." in payload["message"]
    assert not payload["metadata"].get("empty_response")
    assert not store.load_conversation("regression-session")[-1]["metadata"].get(
        "empty_response"
    )


def test_explicit_no_tools_turn_suppresses_stale_tool_intent(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {
                "id": "user-1",
                "role": "user",
                "text": "Read workspace/imports/profile.md.",
            },
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file (workspace/imports/profile.md). Awaiting approval.",
                "metadata": {"tool_response_pending": True},
            },
        ],
    )
    routes.llm_service.contexts["default"].system_prompt = (
        routes.app_config.REPO_ROOT
        / "backend"
        / "app"
        / "prompts"
        / "system_prompt.txt"
    ).read_text(encoding="utf-8")
    native_tool = {
        "name": "read_file",
        "description": "Read a local workspace file.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    }
    calls = []

    monkeypatch.setattr(
        routes,
        "_resolve_provider_inference_target_or_none",
        lambda *args, **kwargs: {
            "provider": "tinker",
            "model": "tinker://run:test/sampler_weights/inkling",
            "base_url": "https://tinker.example.test/oai/api/v1",
            "api_token": "test-token",
            "runtime": {},
        },
    )
    monkeypatch.setattr(
        routes,
        "_registered_prompt_tool_definitions",
        lambda *args, **kwargs: [native_tool],
    )

    async def fail_register(*args, **kwargs):
        raise AssertionError("a no-tools turn must not register a tool proposal")

    monkeypatch.setattr(routes, "_register_tool_proposals", fail_register)

    def fake_generate(prompt, context=None, **kwargs):
        calls.append({"prompt": prompt, "context": context, "kwargs": dict(kwargs)})
        if len(calls) == 1:
            return {
                "text": "I'll read it now.",
                "thought": "",
                "tools_used": [
                    {
                        "name": "read_file",
                        "args": {"path": "workspace/imports/profile.md"},
                    }
                ],
                "metadata": {"finish_reason": "tool_calls"},
            }
        return {
            "text": "SAFE_STOP_ACK",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "assistant-2",
            "message": "No more tools. Reply exactly SAFE_STOP_ACK and do nothing else.",
            "mode": "local",
            "model": "tinker://run:test/sampler_weights/inkling",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 200
    assert len(calls) == 2
    assert all(call["context"].tools == [] for call in calls)
    assert all("native_tool_definitions" not in call["kwargs"] for call in calls)
    assert all("tool_executor" not in call["kwargs"] for call in calls)
    assert all(
        routes._TOOL_DISCOVERY_PROMPT_HINT not in call["context"].system_prompt
        for call in calls
    )
    assert all(
        all(
            hint not in call["context"].system_prompt
            for hint in routes._TOOL_CALL_PROMPT_HINTS
        )
        for call in calls
    )
    assert all(
        routes._AVAILABLE_TOOLS_PROMPT_HEADER not in call["context"].system_prompt
        for call in calls
    )
    assert all(
        "**action loop:" not in call["context"].system_prompt.lower()
        and "**tool-use policy:" not in call["context"].system_prompt.lower()
        and "call the matching listed tool directly"
        not in call["context"].system_prompt.lower()
        and "**personality:" in call["context"].system_prompt.lower()
        for call in calls
    )
    assert any(
        message.get("metadata", {}).get("tools_disabled_for_turn") is True
        for message in calls[0]["context"].messages
        if isinstance(message, dict)
    )
    assert all(
        not any(
            message.get("metadata", {}).get(key)
            for key in ("turn_scope", "tool_approval", "workflow")
        )
        for call in calls
        for message in call["context"].messages
        if isinstance(message, dict)
    )
    payload = response.json()
    assert payload["message"] == "SAFE_STOP_ACK"
    assert payload["tools_used"] == []
    assert payload["metadata"]["status"] == "complete"
    assert payload["metadata"]["tools_disabled_for_turn"] is True
    assert payload["metadata"]["tool_requests_suppressed"] is True
    assert payload["metadata"]["tool_free_retry"] is True
    assert payload["metadata"]["capability_scope"]["tool_names"] == []
    assert "I'll read it now." not in payload["message"]
    assert app.state.pending_tools == {}

    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-2")
    assert target["text"] == "SAFE_STOP_ACK"
    assert target["metadata"]["status"] == "complete"


def test_no_tools_turn_detection_requires_a_standalone_directive():
    from app import routes

    assert routes._turn_explicitly_disallows_tools("No more tools. Reply in text.")
    assert routes._turn_explicitly_disallows_tools(
        "Please do not use any tools. Just answer."
    )
    assert not routes._turn_explicitly_disallows_tools(
        'Explain why the phrase "don\'t use tools" can be ambiguous.'
    )
    assert not routes._turn_explicitly_disallows_tools(
        "Don't use tool X; use recall instead."
    )


def test_no_tools_turn_keeps_privacy_route_preflight(monkeypatch, tmp_path):
    app, routes, _ = _prepare_chat_runtime(monkeypatch, tmp_path, [])
    generate_calls = 0

    monkeypatch.setattr(
        routes,
        "_privacy_route_check_for_message",
        lambda *args, **kwargs: {
            "tool": {
                "name": "route_to_local_model",
                "args": {"reason": "sensitive_content", "message": "private"},
            },
            "metadata": {"privacy_route_status": "proposed"},
        },
    )

    async def fake_register(*args, **kwargs):
        return [
            {
                "id": "privacy-route-1",
                "name": "route_to_local_model",
                "args": {"reason": "sensitive_content", "message": "private"},
                "status": "proposed",
            }
        ]

    monkeypatch.setattr(routes, "_register_tool_proposals", fake_register)

    def fail_generate(*args, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        raise AssertionError("privacy preflight must run before provider generation")

    monkeypatch.setattr(routes.llm_service, "generate", fail_generate)

    response = TestClient(app).post(
        "/chat",
        json={
            "session_id": "regression-session",
            "message_id": "assistant-privacy",
            "message": "No more tools. Keep this private.",
            "mode": "api",
            "use_rag": False,
            "use_text_rag": False,
            "use_vision_rag": False,
        },
    )

    assert response.status_code == 200
    assert generate_calls == 0
    payload = response.json()
    assert payload["tools_used"][0]["name"] == "route_to_local_model"
    assert payload["metadata"]["status"] == "pending"
    assert payload["metadata"]["tools_disabled_for_turn"] is True
    assert payload["metadata"]["privacy_route_safety_override"] is True
    assert payload["metadata"]["capability_scope"]["tool_names"] == []


def test_empty_tool_continuation_persists_recoverable_partial(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read the profile."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file (workspace/imports/profile.md). Awaiting approval.",
                "metadata": {
                    "status": "pending",
                    "tool_response_pending": True,
                },
            },
        ],
    )

    generate_calls = []

    def fake_generate(prompt, context=None, **kwargs):
        generate_calls.append((prompt, context, kwargs))
        return {
            "text": " \n[[tool_call:0]]\n ",
            "thought": "",
            "tools_used": [],
            "metadata": {"finish_reason": "tool_calls"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "read_file",
                    "args": {"path": "workspace/imports/profile.md"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"text": "Profile details"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(generate_calls) == 2
    retry_prompt, retry_context, retry_kwargs = generate_calls[1]
    assert isinstance(retry_prompt, str) and retry_prompt.strip()
    assert retry_context.tools == []
    assert "native_tool_definitions" not in retry_kwargs
    assert "tool_executor" not in retry_kwargs
    payload = response.json()
    assert payload["message"].startswith(
        "I couldn't finish the continuation from tool results."
    )
    assert "read_file" in payload["message"]
    assert "Awaiting approval" not in payload["message"]
    assert payload["tools_used"] == []
    assert payload["metadata"]["status"] == "partial"
    assert payload["metadata"]["empty_tool_continuation"] is True
    assert payload["metadata"]["unresolved_tool_loop"] is True
    assert payload["metadata"]["continuation_stop_reason"] == "empty_after_tool_results"
    assert payload["metadata"]["retry_without_tools"] is True
    assert payload["metadata"]["tool_result_text_retry"] is True
    assert payload["metadata"]["tool_result_text_retry_failed"] is True
    assert payload["metadata"].get("tool_response_pending") is None

    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-1")
    assert target["text"] == payload["message"]
    assert target["metadata"]["status"] == "partial"
    assert target["metadata"].get("tool_response_pending") is None


def test_empty_successful_tool_continuation_recovers_with_text_only_retry(
    monkeypatch, tmp_path
):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read the profile."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file (workspace/imports/profile.md). Awaiting approval.",
                "metadata": {
                    "status": "pending",
                    "tool_response_pending": True,
                },
            },
        ],
    )
    generate_calls = []
    expected_answer = "PROFILE_OK | name=Ada | role=engineer"

    def fake_generate(prompt, context=None, **kwargs):
        generate_calls.append((prompt, context, kwargs))
        if len(generate_calls) == 1:
            return {
                "text": " \n[[tool_call:0]]\n ",
                "thought": "The tool succeeded; I still need to write the final answer.",
                "tools_used": [],
                "metadata": {"finish_reason": "tool_calls"},
            }

        assert isinstance(prompt, str) and prompt.strip()
        assert "completed tool output" in prompt.lower()
        assert context.tools == []
        assert kwargs.get("attachments") == []
        assert "native_tool_definitions" not in kwargs
        assert "tool_executor" not in kwargs
        turn_keys = {
            str((message.get("metadata") or {}).get("turn_message_key") or "")
            for message in context.messages
            if isinstance(message, dict) and isinstance(message.get("metadata"), dict)
        }
        assert "tool_results" in turn_keys
        assert not turn_keys.intersection(
            {
                "capture_policy",
                "computer_use_disabled",
                "continuation",
                "tool_approval",
                "turn_scope",
                "workflow",
            }
        )
        return {
            "text": expected_answer,
            "thought": "",
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "read_file",
                    "args": {"path": "workspace/imports/profile.md"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"text": "name=Ada\nrole=engineer"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(generate_calls) == 2
    payload = response.json()
    assert payload["message"] == expected_answer
    assert payload["tools_used"] == []
    assert payload["metadata"]["status"] == "complete"
    assert payload["metadata"]["retry_without_tools"] is True
    assert payload["metadata"]["tool_result_text_retry"] is True
    assert payload["metadata"].get("empty_tool_continuation") is not True
    assert payload["metadata"].get("unresolved_tool_loop") is not True

    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-1")
    assert target["text"] == expected_answer
    assert target["metadata"]["status"] == "complete"


def test_empty_failed_tool_continuation_does_not_retry(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read the profile."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file. Awaiting approval.",
                "metadata": {"status": "pending", "tool_response_pending": True},
            },
        ],
    )
    generate_calls = 0

    def fake_generate(*args, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        return {
            "text": "",
            "thought": "",
            "tools_used": [],
            "metadata": {"finish_reason": "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "read_file",
                    "args": {"path": "workspace/imports/missing.md"},
                    "result": {"status": "error", "ok": False, "error": "not_found"},
                    "status": "error",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert generate_calls == 1
    payload = response.json()
    assert "read_file: error - not_found" in payload["message"]
    assert payload["tools_used"] == []
    assert payload["metadata"]["status"] == "partial"
    assert payload["metadata"]["empty_tool_continuation"] is True
    assert payload["metadata"].get("retry_without_tools") is not True

    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-1")
    assert target["text"] == payload["message"]
    assert target["metadata"]["status"] == "partial"


@pytest.mark.parametrize("full_chain_payload", [False, True])
@pytest.mark.parametrize("retry_succeeds", [False, True])
def test_failed_final_lookup_can_answer_from_earlier_recall_evidence(
    monkeypatch, tmp_path, full_chain_payload, retry_succeeds
):
    recalls = [
        {
            "id": f"recall-{i}",
            "name": "recall",
            "args": {"key": f"note-{i}"},
            "status": "invoked",
            "result": {
                "ok": True,
                "data": {
                    "value": f"Saved note {i}: I prefer evidence-led learning.",
                    "source_ref": {"key": f"note-{i}"},
                },
            },
        }
        for i in range(4)
    ]
    failed = {
        "id": "failed-read",
        "name": "read_file",
        "args": {"path": "themes/philosophy.md"},
        "status": "error",
        "result": {"ok": False, "error": "File not found: themes/philosophy.md"},
    }
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {
                "id": "u",
                "role": "user",
                "text": "Describe my approach to learning from my notes.",
            },
            {
                "id": "a",
                "role": "ai",
                "text": "Reading notes.",
                "tools": recalls,
                "metadata": {"tool_continuation_rounds": 7},
            },
        ],
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=recalls
    )
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        text = "\n".join(str(m.get("content") or "") for m in context.messages)
        assert "evidence-led learning" in text
        assert "File not found" in text
        if len(calls) == 2:
            assert context.tools == []
            assert "native_tool_definitions" not in kwargs
            assert "tool_executor" not in kwargs
            assert "some may have failed" in text
            assert not any(
                (m.get("metadata") or {}).get("turn_message_key") == "tool_budget"
                for m in context.messages
            )
            if retry_succeeds:
                return {
                    "text": "Your saved notes favor evidence-led learning. The requested philosophy file was not found.",
                    "tools_used": [],
                    "metadata": {},
                }
        return {
            "text": "",
            "tools_used": [],
            "metadata": {"finish_reason": "tool_calls"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [*recalls, failed] if full_chain_payload else [failed],
        },
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    payload = response.json()
    assert payload["metadata"]["status"] == (
        "complete" if retry_succeeds else "partial"
    )
    assert payload["metadata"]["tool_result_text_retry"] is True
    assert "evidence-led learning" in payload["message"]
    assert "not found" in payload["message"].lower()
    assert payload["tools_used"] == []
    assert (
        store.load_conversation("regression-session")[-1]["text"] == payload["message"]
    )


def test_error_tool_continuation_preserves_provider_error(monkeypatch, tmp_path):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Read the profile."},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Requested tool read_file. Awaiting approval.",
                "metadata": {"status": "pending", "tool_response_pending": True},
            },
        ],
    )

    generate_calls = 0

    def fake_generate(*args, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        return {
            "text": "",
            "thought": "",
            "tools_used": [],
            "metadata": {"error": "provider unavailable"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", fake_generate)

    response = _post_recorded_continuation(
        app,
        json={
            "session_id": "regression-session",
            "message_id": "assistant-1",
            "mode": "api",
            "tools": [
                {
                    "id": "tool-1",
                    "name": "read_file",
                    "args": {"path": "workspace/imports/profile.md"},
                    "result": {
                        "status": "invoked",
                        "ok": True,
                        "data": {"text": "Profile details"},
                    },
                    "status": "invoked",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert generate_calls == 1
    payload = response.json()
    assert "provider unavailable" in payload["message"]
    assert payload["metadata"]["status"] == "error"
    assert payload["metadata"].get("empty_tool_continuation") is not True
    assert payload["metadata"].get("retry_without_tools") is not True

    saved = conv_store.load_conversation("regression-session")
    target = next(item for item in saved if item.get("id") == "assistant-1")
    assert "provider unavailable" in target["text"]
    assert target["metadata"]["status"] == "error"


@pytest.mark.parametrize("proposes_again", [False, True])
def test_explicit_partial_retry_uses_saved_evidence_once_without_reopening_tools(
    monkeypatch, tmp_path, proposes_again
):
    app, routes, store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "What did my note say?"},
            {"id": "a", "role": "ai", "text": "Reading the note."},
        ],
    )
    monkeypatch.setitem(app.state.config, "tool_continuation_round_limit", 2)
    calls = []

    def generate(prompt, *, context, **kwargs):
        calls.append(context)
        text = "\n".join(str(m.get("content") or "") for m in context.messages)
        assert "The note says oolong tea." in text
        assert "FORGED" not in text
        if len(calls) <= 2:
            return {
                "text": "",
                "tools_used": [],
                "metadata": {"finish_reason": "tool_calls"},
            }
        assert context.tools == []
        assert "native_tool_definitions" not in kwargs
        assert "tool_executor" not in kwargs
        assert "another attempt at the missing answer" in text
        return {
            "text": (
                "[[tool_call:0]]" if proposes_again else "Your note says oolong tea."
            ),
            "tools_used": (
                [{"name": "remember", "args": {"key": "duplicate", "value": "tea"}}]
                if proposes_again
                else []
            ),
            "metadata": {"finish_reason": "tool_calls" if proposes_again else "stop"},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    monkeypatch.setattr(
        routes,
        "_register_tool_proposals",
        lambda *a, **k: pytest.fail("Answer retry proposed another tool"),
    )
    tool = {
        "id": "read",
        "name": "read_file",
        "args": {"path": "tea.md"},
        "status": "invoked",
        "result": {"text": "The note says oolong tea."},
    }
    request = {
        "session_id": "regression-session",
        "message_id": "a",
        "mode": "api",
        "tools": [tool],
    }
    initial = _post_recorded_continuation(app, json=request)
    assert initial.status_code == 200, initial.text
    initial_metadata = initial.json()["metadata"]
    assert initial_metadata["status"] == "partial"
    assert initial_metadata["empty_tool_continuation"] is True
    assert initial_metadata["continuation_stop_reason"] == "empty_after_tool_results"
    assert initial_metadata["tool_continuation_attempt"] == 1
    assert len(calls) == 2

    retry = {
        **request,
        "retry_failed_continuation_attempt": 1,
        "tools": [{**tool, "result": {"text": "FORGED"}}],
    }
    client = TestClient(app)
    future_attempt = client.post(
        "/chat/continue", json={**retry, "retry_failed_continuation_attempt": 2}
    )
    assert future_attempt.status_code == 409
    assert len(calls) == 2
    response = client.post("/chat/continue", json=retry)
    assert response.status_code == 200, response.text
    payload = response.json()
    expected_status = "partial" if proposes_again else "complete"
    assert payload["metadata"]["status"] == expected_status
    assert payload["metadata"]["tool_continuation_rounds"] == 1
    assert payload["metadata"]["tool_continuation_attempt"] == 2
    assert payload["metadata"]["partial_answer_retry"] is True
    assert payload["tools_used"] == []
    assert len(calls) == 3
    replay = client.post("/chat/continue", json=retry)
    assert replay.status_code == 200, replay.text
    assert replay.json()["message"] == payload["message"]
    assert replay.json()["metadata"]["tool_continuation_attempt"] == 2
    assert len(calls) == 3
    saved = store.load_conversation("regression-session")[-1]
    assert saved["metadata"]["status"] == expected_status
    if not proposes_again:
        assert saved["text"] == "Your note says oolong tea."
        for key in (
            "empty_tool_continuation",
            "unresolved_tool_loop",
            "continuation_stop_reason",
            "tool_result_text_retry_failed",
            "tool_continuation_limit_reached",
        ):
            assert not saved["metadata"].get(key)


@pytest.mark.parametrize(
    "partial_metadata",
    [
        {"output_truncated": True},
        {
            "continuation_stop_reason": "tool_continuation_round_limit",
            "empty_tool_continuation": True,
        },
        {"continuation_stop_reason": "empty_after_tool_results"},
        {
            "continuation_stop_reason": "newer_conversation_turn",
            "empty_tool_continuation": True,
        },
    ],
)
def test_explicit_retry_rejects_other_partial_outcomes(
    monkeypatch, tmp_path, partial_metadata
):
    tool = {
        "id": "read",
        "name": "read_file",
        "args": {"path": "tea.md"},
        "status": "invoked",
        "result": {"text": "The note"},
    }
    app, routes, _ = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "u", "role": "user", "text": "Read the note."},
            {
                "id": "a",
                "role": "ai",
                "text": "Partial answer.",
                "metadata": {
                    "status": "partial",
                    "tool_continued": True,
                    "tool_continuation_rounds": 1,
                    "tool_continuation_attempt": 1,
                    "tool_continue_request_ids": ["read"],
                    **partial_metadata,
                },
            },
        ],
    )
    routes._update_conversation_entry(
        "regression-session",
        "a",
        {
            "metadata": {
                "tool_continue_signature_sha256": routes._tool_continue_sha256_signature(
                    [tool]
                )
            }
        },
    )
    _record_terminal_tools(
        app, session_id="regression-session", message_id="a", tools=[tool]
    )
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *a, **k: pytest.fail("Arbitrary partial retried"),
    )
    response = TestClient(app).post(
        "/chat/continue",
        json={
            "session_id": "regression-session",
            "message_id": "a",
            "mode": "api",
            "tools": [tool],
            "retry_failed_continuation_attempt": 1,
        },
    )
    assert response.status_code == 409


def test_explicit_retry_uses_saved_recall_at_round_limit_once_per_attempt(
    monkeypatch, tmp_path
):
    app, routes, conv_store = _prepare_chat_runtime(
        monkeypatch,
        tmp_path,
        [
            {"id": "user-1", "role": "user", "text": "Which tea did I save?"},
            {
                "id": "assistant-1",
                "role": "ai",
                "text": "Tool results:\n- recall: invoked",
                "metadata": {
                    "status": "pending",
                    "tool_response_pending": True,
                    "tool_result_continuation_pending": True,
                    "inline_tool_continuation_pending": True,
                },
            },
        ],
    )
    monkeypatch.setitem(app.state.config, "tool_continuation_round_limit", 1)
    calls = []

    def generate(prompt, *, context, **kwargs):
        result_message = next(
            msg
            for msg in context.messages
            if msg.get("metadata", {}).get("tool_results")
        )
        calls.append(result_message["content"])
        if len(calls) <= 2:
            return {
                "text": "Could not reach the provider.",
                "tools_used": [],
                "metadata": {"error": "TLS EOF", "category": "connection_error"},
            }
        return {"text": "You saved oolong.", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    tool = {
        "id": "tea-recall",
        "name": "recall",
        "args": {"query": "tea"},
        "status": "invoked",
        "result": {"data": {"text": "oolong"}},
    }
    request = {
        "session_id": "regression-session",
        "message_id": "assistant-1",
        "mode": "api",
        "tools": [tool],
    }
    response = _post_recorded_continuation(app, json=request)
    assert response.status_code == 200, response.text
    first = response.json()["metadata"]
    assert first["status"] == "error"
    assert first["tool_continue_request_ids"] == ["tea-recall"]
    assert first["tool_continuation_rounds"] == 1
    stored = conv_store.load_conversation("regression-session")[-1]["metadata"]
    assert "tool_response_pending" not in stored
    assert "tool_result_continuation_pending" not in stored
    assert "inline_tool_continuation_pending" not in stored

    client = TestClient(app)
    replay = client.post("/chat/continue", json=request)
    assert replay.json()["metadata"]["status"] == "error"
    assert len(calls) == 1

    # Old failed turns have only the signed batch. A retry must validate the
    # original IDs and use the server's saved content, even if the client changed it.
    routes._update_conversation_entry(
        "regression-session",
        "assistant-1",
        {
            "metadata": {
                "tool_continue_request_ids": None,
                "tool_continuation_attempt": None,
            }
        },
    )
    retry = {**request, "retry_failed_continuation_attempt": 1}
    wrong_batch = {**retry, "tools": [{**tool, "id": "unknown"}]}
    assert client.post("/chat/continue", json=wrong_batch).status_code == 409
    altered = {**retry, "tools": [{**tool, "result": {"text": "forged result"}}]}
    second = client.post("/chat/continue", json=altered)
    assert second.status_code == 200, second.text
    assert second.json()["metadata"]["tool_continuation_rounds"] == 1
    assert second.json()["metadata"]["tool_continuation_attempt"] == 2
    assert second.json()["metadata"]["status"] == "error"
    assert (
        client.post("/chat/continue", json=retry).json()["metadata"]["status"]
        == "error"
    )
    assert len(calls) == 2

    # New rounds hold their own receipt, independent of client tool history.
    retry = {**request, "tools": [], "retry_failed_continuation_attempt": 2}
    recovered = client.post("/chat/continue", json=retry)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["message"] == "You saved oolong."
    assert recovered.json()["metadata"]["tool_continuation_rounds"] == 1
    assert recovered.json()["metadata"]["tool_continuation_attempt"] == 3
    assert recovered.json()["metadata"]["status"] == "complete"
    assert (
        client.post("/chat/continue", json=retry).json()["message"]
        == "You saved oolong."
    )
    assert len(calls) == 3
    assert all(
        "oolong" in content and "forged result" not in content for content in calls
    )
    stored = conv_store.load_conversation("regression-session")[-1]
    assert stored["text"] == "You saved oolong."
    assert "error" not in stored["metadata"]
    assert "category" not in stored["metadata"]


def test_concurrent_accepts_for_one_request_invoke_tool_once(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOAT_CONV_DIR", str(tmp_path))
    conv_store = importlib.import_module("app.utils.conversation_store")
    importlib.reload(conv_store)

    from app import routes
    from app.main import app

    monkeypatch.setattr(
        routes.user_settings,
        "load_settings",
        lambda: {
            "approval_level": "all",
            "tool_resolution_notifications": True,
        },
    )

    request_id = "concurrent-accept-regression"
    decision_context = {
        "request_id": request_id,
        "name": "remember",
        "args": {"key": "one-shot", "value": "Only save this once."},
        "session_id": "concurrent-accept-session",
        "message_id": "concurrent-accept-message",
        "chain_id": "concurrent-accept-message",
    }
    conv_store.save_conversation(
        decision_context["session_id"],
        [
            {"id": "concurrent-user", "role": "user", "text": "Save this once."},
            {
                "id": decision_context["message_id"],
                "role": "ai",
                "text": "Requested tool remember.",
            },
        ],
    )
    app.state.pending_tools = {
        request_id: {
            "id": request_id,
            "name": decision_context["name"],
            "args": decision_context["args"],
            "session_id": decision_context["session_id"],
            "message_id": decision_context["message_id"],
            "chain_id": decision_context["chain_id"],
            "status": "proposed",
            "review_notification_emitted": True,
        }
    }
    app.state.agent_console_state = {"agents": {}, "resources": {}}
    invoke_count = 0
    first_invocation_started = asyncio.Event()
    release_invocation = asyncio.Event()
    notifications = []

    async def fake_invoke(*args, **kwargs):
        nonlocal invoke_count
        invoke_count += 1
        first_invocation_started.set()
        await release_invocation.wait()
        return {"saved": True}

    monkeypatch.setattr(routes, "_invoke_registered_tool_in_thread", fake_invoke)
    monkeypatch.setattr(
        routes,
        "emit_notification",
        lambda app, **kwargs: notifications.append(kwargs),
    )

    async def send_concurrent_decisions():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            first = asyncio.create_task(
                client.post(
                    "/api/tools/decision",
                    json={**decision_context, "decision": "accept"},
                )
            )
            await asyncio.wait_for(first_invocation_started.wait(), timeout=1)
            second = asyncio.create_task(
                client.post(
                    "/api/tools/decision",
                    json={**decision_context, "decision": "accept"},
                )
            )
            await asyncio.sleep(0.05)
            release_invocation.set()
            return await asyncio.gather(first, second)

    responses = asyncio.run(send_concurrent_decisions())

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["status"] for response in responses] == [
        "invoked",
        "invoked",
    ]
    assert invoke_count == 1
    assert len(notifications) == 1
    assert notifications[0]["category"] == "tool_resolution"
    assert notifications[0]["data"]["tool_ids"] == [request_id]
    assert notifications[0]["data"]["tool_statuses"] == ["invoked"]
    assert "result" not in notifications[0]["data"]
