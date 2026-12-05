"""One approved, ephemeral read may follow a model-selected reference or cursor."""

import json

import pytest
from app import routes, tools
from app.main import app
from app.services import private_memory_investigation as investigation
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.tool_specs import get_tool_specs
from app.utils import conversation_store
from app.utils.memory_versions import MemoryVersions

SESSION = "private-followup-test"
DETAIL = "TINY-VIOLET-FOOTNOTE"


@pytest.fixture
def private_chat(monkeypatch, tmp_path):
    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    manager.upsert_item("studio", "Opening wording. " + ("pears " * 170) + DETAIL)
    manager.upsert_item("studio", "Current wording.")
    monkeypatch.setitem(app.state._state, "private_history_investigations", {})
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    generated = []

    def run(model, original=None, *, auto=False, inline=False, discovery=False):
        args = original or {"key": "studio"}
        if auto:
            monkeypatch.setattr(
                routes.user_settings,
                "USER_SETTINGS_PATH",
                tmp_path / "owner-settings.json",
            )
            routes.user_settings.save_settings({"approval_level": "auto"})
        else:
            monkeypatch.setattr(routes, "tool_allowed_in_workflow", lambda *_: True)

        ordinary_called = False

        def propose(*_args, **_kwargs):
            nonlocal ordinary_called
            if discovery and not ordinary_called:
                ordinary_called = True
                return {
                    "text": "",
                    "thought": "",
                    "metadata": {},
                    "tools_used": [{"name": "recall", "args": {"key": "studio"}}],
                }
            if inline:
                text, candidates = routes.llm_service._extract_inline_tool_calls(
                    tool_request(args)
                )
                [candidate] = candidates
                return {
                    "text": text,
                    "thought": "",
                    "metadata": {"inline_tool_payload": candidate["raw"]},
                    "tools_used": [
                        {"name": candidate["name"], "args": candidate["args"]}
                    ],
                }
            return {
                "text": "",
                "thought": "",
                "metadata": {},
                "tools_used": [{"name": investigation.TOOL, "args": args}],
            }

        monkeypatch.setattr(routes.llm_service, "generate", propose)

        def synthesize(question, ctx, **_kwargs):
            page = json.loads(ctx.system_prompt.rsplit("\n", 1)[1])
            generated.append(page)
            return {"text": model(page), "tools_used": []}

        monkeypatch.setattr(routes.llm_service, "_generate_via_local", synthesize)
        opened = client.post(
            "/api/chat",
            json={
                "session_id": SESSION,
                "message_id": "q",
                "message": "What did the original wording say?",
                "mode": "local",
                "force_tool_review": not auto,
                "context": {
                    "tools": get_tool_specs(
                        ["recall", investigation.TOOL]
                        if discovery
                        else [investigation.TOOL]
                    )
                },
            },
        )
        opened.raise_for_status()
        [event] = opened.json()["tools_used"]
        if discovery:
            assert event["name"] == "recall" and event["status"] == "invoked"
            assert event["args"]["key"] == "studio"
            opened = client.post(
                "/api/chat/continue",
                json={
                    "session_id": SESSION,
                    "message_id": "q",
                    "mode": "local",
                    "tools": [event],
                },
            )
            opened.raise_for_status()
            [event] = opened.json()["tools_used"]
        assert event["name"] == investigation.TOOL and event["args"] == {}
        if auto:
            assert event["approval"] == "auto" and event["status"] == "invoked"
            authority = app.state.private_history_investigations[event["id"]]
            assert authority.approved and authority.args == args
            assert args["query"] not in opened.text
        else:
            decision = client.post(
                "/api/tools/decision",
                json={
                    "request_id": event["id"],
                    "session_id": SESSION,
                    "message_id": "q",
                    "decision": "accept",
                },
            )
            decision.raise_for_status()
            assert DETAIL not in opened.text + decision.text
        return client.post(
            "/api/chat/continue",
            json={
                "session_id": SESSION,
                "message_id": "q",
                "mode": "local",
                "tools": [event]
                if auto
                else [
                    {"id": event["id"], "name": investigation.TOOL, "status": "invoked"}
                ],
            },
        )

    return run, generated, manager, client


def tool_request(args, name=investigation.TOOL):
    return json.dumps({"tool": name, "args": args})


@pytest.mark.parametrize(
    ("inline", "discovery"),
    [(False, False), (True, False), (True, True)],
    ids=["structured", "inline", "after-recall"],
)
def test_auto_approval_invokes_private_history_without_manual_decision(
    private_chat, monkeypatch, inline, discovery
):
    run, pages, _, client = private_chat
    literal = "Opening wording."
    observed = []
    real_emit = routes.hooks.emit

    def capture(event_name, event, *args, **kwargs):
        if event_name == routes.hooks.AFTER_LLM_RESPONSE_EVENT:
            observed.append(json.dumps(event.raw_response))
        return real_emit(event_name, event, *args, **kwargs)

    monkeypatch.setattr(routes.hooks, "emit", capture)

    def model(page):
        if page["followup_available"]:
            [original] = page["results"]
            assert literal in original["excerpt"]
            return tool_request(original["source_ref"])
        assert DETAIL in page["results"][0]["excerpt"]
        return "I found the earlier footnote: " + DETAIL

    response = run(
        model,
        {"key": "studio", "query": literal},
        auto=True,
        inline=inline,
        discovery=discovery,
    )
    response.raise_for_status()
    answer = response.json()
    assert DETAIL in answer.pop("private_memory_answer")
    assert len(pages) == 2 and response.headers["cache-control"] == "no-store"
    assert answer["message"] == investigation.NOTICE and DETAIL not in json.dumps(
        answer
    )
    shared = client.get(f"/conversations/{SESSION}/export?format=json").text
    assert (
        investigation.NOTICE in shared
        and literal not in shared
        and DETAIL not in shared
    )
    assert not app.state.private_history_investigations
    assert observed and all(literal not in raw for raw in observed)


def test_shared_tool_metadata_preserves_other_calls_and_does_not_mutate_private_authority():
    private = {
        "name": investigation.TOOL,
        "args": {"query": "PRIVATE_SEARCH_WORD"},
        "response_item": {"arguments": "PRIVATE_SEARCH_WORD"},
    }
    public = {"name": "recall", "args": {"key": "public-index"}}
    first = tool_request(private["args"])
    second = tool_request(public["args"], "recall")
    result = {
        "tools_used": [private, public],
        "metadata": {
            "inline_tool_payload": first,
            "inline_tool_payloads": [first, second],
        },
    }
    investigation.redact_inline_metadata(result)
    shared = investigation.observer_response(result)
    assert "PRIVATE_SEARCH_WORD" not in json.dumps(shared)
    assert (
        shared["tools_used"][1] == public
        and shared["metadata"]["inline_tool_payloads"][1] == second
    )
    assert result["tools_used"][0]["args"] == {"query": "PRIVATE_SEARCH_WORD"}


def test_model_uses_returned_id_to_read_longer_excerpt_without_shared_egress(
    private_chat,
):
    run, pages, _, client = private_chat

    def model(page):
        if page["followup_available"]:
            [original] = [row for row in page["results"] if row["origin"] == "original"]
            assert original["truncated"] and DETAIL not in original["excerpt"]
            return tool_request(original["source_ref"])
        assert any(DETAIL in row["excerpt"] for row in page["results"])
        return "The footnote says " + DETAIL

    response = run(model)
    response.raise_for_status()
    assert len(pages) == 2 and response.headers["cache-control"] == "no-store"
    shared = response.json()
    assert DETAIL in shared.pop("private_memory_answer")
    assert DETAIL not in json.dumps(shared)
    assert DETAIL not in json.dumps(conversation_store.load_conversation(SESSION))
    assert DETAIL not in client.get(f"/conversations/{SESSION}/export?format=json").text
    assert not app.state.private_history_investigations


def test_ordinary_private_answer_needs_only_one_generation(private_chat):
    run, pages, *_ = private_chat
    response = run(lambda _: "Here is the answer.")
    assert response.json()["private_memory_answer"] == "Here is the answer."
    assert len(pages) == 1


def test_exact_followup_stays_near_original_late_literal(private_chat):
    run, pages, manager, _ = private_chat
    manager.upsert_item(
        "notes",
        "Beginning. "
        + ("amber " * 600)
        + "the archive needle "
        + ("leaf " * 190)
        + DETAIL,
    )

    def model(page):
        [row] = page["results"]
        assert "the archive needle" in row["excerpt"]
        if page["followup_available"]:
            assert DETAIL not in row["excerpt"]
            return tool_request(row["source_ref"])
        assert DETAIL in row["excerpt"]
        return "I found the footnote."

    response = run(model, {"key": "notes", "query": "the archive needle"})
    assert response.json()["private_memory_answer"] == "I found the footnote."
    assert len(pages) == 2


@pytest.mark.parametrize(
    "fault",
    ["fabricated_id", "different_key", "scope", "write", "mixed", "loop", "revoked"],
)
def test_tampering_and_repeat_requests_cannot_expand_a_private_read(
    private_chat, fault
):
    run, pages, manager, _ = private_chat

    def model(page):
        ref = page["results"][0]["source_ref"]
        if fault == "fabricated_id":
            return tool_request({**ref, "version_id": 98765})
        if fault == "different_key":
            return tool_request({**ref, "key": "unrelated"})
        if fault == "scope":
            return tool_request({"query": "personal", "key": "studio"})
        if fault == "write":
            return tool_request({"key": "other", "value": "changed"}, "remember")
        if fault == "mixed":
            return "Also do " + tool_request(ref)
        if fault == "revoked":
            for record in app.state.private_history_investigations.values():
                record.approved = False
        return tool_request(ref)

    response = run(model)
    assert response.status_code == 409
    assert '"tool"' not in response.text and "98765" not in response.text
    assert len(pages) == (2 if fault == "loop" else 1)
    assert manager.get_item("other", touch=False) is None


def test_erasure_while_model_reads_prevents_reusing_private_excerpt(private_chat):
    run, pages, manager, _ = private_chat

    def model(page):
        if page["followup_available"]:
            original = next(
                hit for hit in page["results"] if hit["origin"] == "original"
            )
            ref = original["source_ref"]
            assert (
                MemoryVersions(manager._store_path).remove(
                    ref["key"], ref["version_id"]
                )["deleted"]
                == 1
            )
            return tool_request(ref)
        assert page["scope_changed"]
        assert all(row["origin"] != "original" for row in page["results"])
        return "The original is no longer available."

    response = run(model)
    assert (
        response.json()["private_memory_answer"]
        == "The original is no longer available."
    )
    assert len(pages) == 2


def test_model_continues_only_returned_cursor_under_original_filters(private_chat):
    run, pages, manager, _ = private_chat
    for i in range(7):
        manager.upsert_item("studio", f"Tagged revision {i}")
    manager.upsert_item("elsewhere", "Tagged elsewhere")

    def model(page):
        if page["followup_available"]:
            assert page["next_cursor"] and len(page["results"]) == 5
            return tool_request({"cursor": page["next_cursor"]})
        assert len(page["results"]) == 7 and not page["incomplete"]
        assert all(
            row["key"] == "studio" and "Tagged" in row["excerpt"]
            for row in page["results"]
        )
        return "I found seven revisions."

    response = run(model, {"key": "studio", "query": "Tagged"})
    assert response.json()["private_memory_answer"] == "I found seven revisions."
    assert len(pages) == 2


@pytest.mark.parametrize(
    "change", [{"key": "different"}, {"query": "other"}, {"cursor": "not-returned"}]
)
def test_returned_cursor_cannot_expand_or_replace_approved_filters(
    private_chat, change
):
    run, pages, manager, _ = private_chat
    for i in range(7):
        manager.upsert_item("studio", f"Tagged revision {i}")

    def model(page):
        assert page["next_cursor"]
        return tool_request({"cursor": page["next_cursor"], **change})

    response = run(model, {"key": "studio", "query": "Tagged"})
    assert response.status_code == 409 and len(pages) == 1


def test_provider_change_before_followup_blocks_second_read(private_chat, monkeypatch):
    run, pages, _, _ = private_chat

    def model(page):
        monkeypatch.setattr(
            routes,
            "_request_data_destination",
            lambda *_: {
                "mode": "api",
                "external": True,
                "endpoint": "https://other.invalid/v1",
            },
        )
        return tool_request(page["results"][0]["source_ref"])

    response = run(model)
    assert response.status_code == 403 and len(pages) == 1


def test_store_change_cannot_reuse_source_ref_from_other_store(
    private_chat, monkeypatch, tmp_path
):
    run, pages, manager, _ = private_chat

    def model(page):
        monkeypatch.setattr(manager, "_store_path", tmp_path / "another.sqlite3")
        return tool_request(page["results"][0]["source_ref"])

    response = run(model)
    assert response.status_code == 409 and len(pages) == 1
    assert not (tmp_path / "another.sqlite3").exists()
