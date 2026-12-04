"""Exercise owner scope, exact tool approval and single-inference voice context."""

import json

import pytest
from app import routes, tools
from app.base_services import LLMService, ModelContext
from app.main import app
from app.services import soul_store
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.tests.test_llmservice_modes import DummyApiResponse
from app.tools import soul
from app.utils import conversation_store


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOAT_DATA_DIR", str(tmp_path))
    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    monkeypatch.setitem(app.state._state, "tool_data_policies", {})
    calls = []
    proposals = []

    def generate(prompt, *, context, **kwargs):
        calls.append((context.to_dict(), kwargs))
        return {
            "text": "Sample response.",
            "tools_used": list(proposals),
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    return client, calls, proposals


def chat(
    client,
    message_id,
    *,
    session="voice-chat",
    mode="api",
    message="Let's discuss this.",
    headers=None,
    review=True
):
    return client.post(
        "/api/chat",
        headers=headers,
        json={
            "session_id": session,
            "message_id": message_id,
            "mode": mode,
            "message": message,
            "use_rag": False,
            "force_tool_review": review,
        },
    )


def test_hosted_authoring_binds_exact_proposal_and_revision(runtime):
    client, calls, proposals = runtime
    soul_store.update(0, use_in_chat=False, text="Owner's untouched line.")
    proposals.append(
        {"name": soul.TOOL, "args": {"observation": "I like spare endings."}}
    )

    def propose(turn):
        response = chat(client, turn)
        response.raise_for_status()
        assert "Owner's untouched line." not in json.dumps(calls[-1], default=str)
        return {
            "request_id": response.json()["tools_used"][0]["id"],
            "decision": "accept",
        }

    first = propose("first")
    tampered = {**first, "args": {"observation": "A different note."}}
    assert client.post("/api/tools/decision", json=tampered).status_code == 409
    assert (
        client.post(
            "/api/tools/decision", headers={"sec-fetch-site": "cross-site"}, json=first
        ).status_code
        == 403
    )
    accepted = client.post("/api/tools/decision", json=first).json()
    assert accepted["status"] == "invoked", accepted
    revision = accepted["result"]["data"]["revision"]
    assert soul_store.read_state()["text"].endswith("I like spare endings.")

    proposals[0]["args"] = {
        "observation": "I like an abrupt ending here.",
        "replaces_revision": revision,
    }
    second = propose("second")
    revised = client.post("/api/tools/decision", json=second).json()
    assert revised["status"] == "invoked", revised
    assert revised["result"]["data"]["revision"] > revision
    final = soul_store.read_state()
    assert (
        "Owner's untouched line." in final["text"]
        and "spare endings" not in final["text"]
    )
    assert "abrupt ending" in final["text"]
    assert final["revisions"][0]["source"] == "chat:voice-chat#second"


def test_owner_auto_approval_writes_without_an_extra_confirmation(runtime, monkeypatch):
    client, _, proposals = runtime
    monkeypatch.setattr(
        routes.user_settings, "load_settings", lambda: {"approval_level": "auto"}
    )
    observation = "I like to return to a question after a pause."
    proposals.append({"name": soul.TOOL, "args": {"observation": observation}})
    response = chat(client, "automatic", review=False)
    response.raise_for_status()
    assert response.json()["tools_used"][0]["status"] == "invoked"
    assert soul_store.read_state()["text"] == observation


def test_fresh_chat_revises_its_own_observation_by_visible_wording(
    runtime, monkeypatch
):
    client, _, proposals = runtime
    previous = "I like to settle the question in the last sentence."
    revised = "I like an open question when the ending has earned it."
    proposals.append({"name": soul.TOOL, "args": {"observation": previous}})

    def accept(proposal):
        response = client.post(
            "/api/tools/decision",
            json={"request_id": proposal["id"], "decision": "accept"},
        )
        response.raise_for_status()
        return response.json()["result"]["data"]["revision"]

    first = chat(client, "first-turn", session="original-chat")
    first.raise_for_status()
    original_revision = accept(first.json()["tools_used"][0])

    def respond(prompt, *, context, _soul_excerpt, **kwargs):
        assert _soul_excerpt == previous
        assert previous not in json.dumps(context.messages)
        return {
            "text": "",
            "metadata": {},
            "tools_used": [
                {
                    "name": soul.TOOL,
                    "args": {"replaces": _soul_excerpt, "observation": revised},
                }
            ],
        }

    monkeypatch.setattr(routes.llm_service, "generate", respond)
    second = chat(client, "later-turn", session="fresh-chat")
    second.raise_for_status()
    proposal = second.json()["tools_used"][0]
    assert proposal["args"] == {"replaces": previous, "observation": revised}
    revision = accept(proposal)
    assert accept(proposal) == revision == original_revision + 1
    assert soul_store.read_state()["text"] == revised
    original = soul_store.read_revision(original_revision)
    assert original["text"] == previous
    assert original["source"] == "chat:original-chat#first-turn"
    assert soul_store.read_revision(revision)["source"] == "chat:fresh-chat#later-turn"


def test_disabled_and_remote_chats_cannot_propose_or_invoke(runtime):
    client, _, proposals = runtime
    args = {"observation": "I like short pauses."}
    proposals.append({"name": soul.TOOL, "args": args})
    disabled = soul_store.update(0, enabled=False)
    assert not chat(client, "off").json()["tools_used"]
    soul_store.update(disabled["revision"], enabled=True)
    assert not chat(client, "remote", headers={"sec-fetch-site": "cross-site"}).json()[
        "tools_used"
    ]
    tool = {"name": soul.TOOL, "args": args}
    for endpoint in ("invoke", "propose"):
        assert client.post("/api/tools/" + endpoint, json=tool).status_code == 403
    assert not soul_store.read_state()["text"]


def test_ordinary_owner_turns_follow_current_excerpt_and_opt_out(runtime):
    client, calls, _ = runtime
    text = "Some silences are worth keeping."
    saved = soul_store.update(0, text="Earlier paragraph. " * 50 + "\n\n" + text)
    for mode in ("local", "api"):
        response = chat(client, mode, mode=mode, message="It's raining again.")
        response.raise_for_status()
        context, kwargs = calls[-1]
        assert kwargs["_soul_excerpt"] == text
        assert "Earlier paragraph" not in json.dumps(calls[-1], default=str)
        assert text not in json.dumps(context) and text not in response.text
    assert not conversation_store.graph_local_only("voice-chat")
    chat(client, "remote", headers={"sec-fetch-site": "cross-site"}).raise_for_status()
    assert "_soul_excerpt" not in calls[-1][1]
    soul_store.update(saved["revision"], use_in_chat=False)
    chat(client, "opt-out").raise_for_status()
    assert "_soul_excerpt" not in calls[-1][1]


def test_local_only_excerpt_keeps_thread_custody(runtime, monkeypatch):
    client, calls, _ = runtime
    monkeypatch.setattr(
        soul_store,
        "chat_excerpt",
        lambda *, hosted: ("", False) if hosted else ("Legacy local voice.", True),
    )
    chat(client, "local", mode="local").raise_for_status()
    assert calls[-1][1]["_soul_excerpt"] == "Legacy local voice."
    assert conversation_store.graph_local_only("voice-chat")
    assert chat(client, "cloud").status_code == 409


def test_tool_continuation_reads_the_current_voice(runtime):
    client, calls, proposals = runtime
    original = "I like a serious ending."
    observation = "Sometimes I prefer to leave it unresolved."
    soul_store.update(0, text=original)
    proposals.append({"name": soul.TOOL, "args": {"observation": observation}})
    opened = chat(client, "first").json()["tools_used"][0]
    assert calls[-1][1]["_soul_excerpt"] == original
    decision = client.post(
        "/api/tools/decision", json={"request_id": opened["id"], "decision": "accept"}
    )
    assert decision.json()["status"] == "invoked"
    proposals.clear()
    response = client.post(
        "/api/chat/continue",
        json={
            "session_id": "voice-chat",
            "message_id": "first",
            "mode": "api",
            "tools": [
                {**opened, "status": "invoked", "result": decision.json()["result"]}
            ],
        },
    )
    response.raise_for_status()
    assert observation in calls[-1][1]["_soul_excerpt"]
    assert observation not in calls[-1][0]["system_prompt"]


@pytest.mark.parametrize("mode", ["api", "local"])
def test_inference_copy_never_enters_cached_context(monkeypatch, mode):
    service = LLMService(mode=mode)
    captured = []
    if mode == "api":
        service.config.update(
            api_url="https://example.test/v1/chat/completions",
            api_key="synthetic",
            api_model="gpt-4.1-mini",
        )

        def capture_request(url, *, json, **kwargs):
            assert url == "https://example.test/v1/chat/completions"
            system = json["messages"][0]
            assert system["role"] == "system"
            captured.append(system["content"][0]["text"])
            return DummyApiResponse({"choices": [{"message": {"content": "Hi."}}]})

        monkeypatch.setattr("app.base_services.http_session.post", capture_request)
    else:
        monkeypatch.setattr(service, "_load_local_model", lambda **_: None)
        monkeypatch.setattr(
            service,
            "_generate_via_local",
            lambda prompt, ctx, **_: captured.append(ctx.system_prompt),
        )
    ctx = ModelContext(system_prompt="Base rules.")
    service.generate("hello", context=ctx, _soul_excerpt="Owner selected.")
    assert "Owner selected." in captured[0]
    assert service.get_context().system_prompt == ctx.system_prompt == "Base rules."
