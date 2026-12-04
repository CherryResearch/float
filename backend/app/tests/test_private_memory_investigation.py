"""Owner-local tool dispatch, provenance and ephemeral private answers."""

import asyncio
import json

import pytest
from app import routes, tools
from app.main import app
from app.services import private_memory_investigation as investigation
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.utils import conversation_store, generate_signature
from starlette.requests import Request

SESSION = "private-history-check"
PRIVATE_ORCHID = "PRIVATE_ORCHID"


@pytest.fixture
def history_runtime(monkeypatch, tmp_path):
    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    manager.upsert_item("job", "Original note about PRIVATE_ORCHID at Linden Studio.")
    manager.upsert_item("job", "Revised note about Linden Studio.")
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    monkeypatch.setitem(app.state._state, "private_history_investigations", {})
    monkeypatch.setattr(routes, "tool_allowed_in_workflow", lambda *_a: True)

    def verify_generation(service, endpoint, model, question, evidence):
        assert "wording" in question
        assert any(
            PRIVATE_ORCHID in row["excerpt"]
            and row["version_id"]
            and row["key"] == "job"
            for row in evidence["results"]
        )
        return "Private answer about PRIVATE_ORCHID"

    monkeypatch.setattr(investigation, "generate_answer", verify_generation)
    return client, manager


def proposal(
    mode="local",
    peer="127.0.0.1",
    args=None,
    name=investigation.TOOL,
    force_review=True,
):
    routes._append_conversation_entry(
        SESSION,
        {"id": "q:user", "role": "user", "text": "What was the earlier wording?"},
    )
    routes._append_conversation_entry(
        SESSION, {"id": "q", "role": "ai", "text": "", "metadata": {"mode": mode}}
    )
    host_request = Request(
        {"type": "http", "app": app, "headers": [], "client": (peer, 7222)}
    )
    return asyncio.run(
        routes._register_tool_proposals(
            host_request,
            tools=[
                {
                    "name": name,
                    "args": args
                    if args is not None
                    else {"key": "job", "query": PRIVATE_ORCHID},
                }
            ],
            session_id=SESSION,
            message_id="q",
            model=None,
            mode=mode,
            default_agent=SESSION,
            force_tool_review=force_review,
        )
    )


def run_private_turn(client, args=None, name=investigation.TOOL):
    opened = proposal(args=args, name=name, force_review=True)[0]
    assert opened["manual_review_required"] and opened["args"] == {}
    assert "approval" not in opened
    assert not app.state.pending_tools[opened["id"]]["server_auto_decide"]
    assert PRIVATE_ORCHID not in json.dumps(app.state.pending_tools)
    decision = client.post(
        "/api/tools/decision",
        json={
            "request_id": opened["id"],
            "decision": "accept",
            "session_id": SESSION,
            "message_id": "q",
        },
    )
    decision.raise_for_status()
    assert (
        decision.json()["status"] == "invoked" and PRIVATE_ORCHID not in decision.text
    )
    return client.post(
        "/api/chat/continue",
        json={
            "session_id": SESSION,
            "message_id": "q",
            "mode": "local",
            "tools": [
                {"id": opened["id"], "name": investigation.TOOL, "status": "invoked"}
            ],
        },
    )


def test_real_tool_reads_private_version_only_for_owner_local_continuation(
    history_runtime,
):
    client, _ = history_runtime
    response = run_private_turn(client)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data.pop("private_memory_answer") == "Private answer about PRIVATE_ORCHID"
    assert PRIVATE_ORCHID not in json.dumps(data)
    assert PRIVATE_ORCHID not in json.dumps(
        conversation_store.load_conversation(SESSION)
    )


@pytest.mark.parametrize(
    ("mode", "peer"),
    [("api", "127.0.0.1"), ("server", "127.0.0.1"), ("local", "192.168.1.8")],
)
def test_hosted_and_paired_turns_cannot_propose(history_runtime, mode, peer):
    assert proposal(mode, peer) == []
    assert (
        proposal(mode, peer, {"query": "What was the earlier wording?"}, "recall") == []
    )


def test_plain_recall_resolves_history_only_after_approval(
    history_runtime, monkeypatch
):
    from app.services import rag_provider

    client, manager = history_runtime
    service = rag_provider.get_rag_service()
    monkeypatch.setattr(tools.memory, "get_rag_service", lambda **kwargs: service)
    client.post(
        "/api/memory/job",
        json={
            "value": "Linden Studio hosts the new exhibit.",
            "vectorize": True,
            "sensitivity": "mundane",
        },
    ).raise_for_status()
    query = "What was the earlier wording about Linden Studio?"
    original_settings = routes.user_settings.load_settings()
    monkeypatch.setattr(
        routes.user_settings,
        "load_settings",
        lambda: {
            **original_settings,
            "approval_level": "auto",
            "recall_requires_approval": True,
        },
    )
    opened = proposal(args={"query": query}, name="recall", force_review=False)[0]
    record = app.state.private_history_investigations[opened["id"]]
    assert record.args == {} and not record.approved
    assert opened["name"] == investigation.TOOL and opened["args"] == {}
    assert query not in json.dumps(app.state.pending_tools)
    client.post(
        "/api/tools/decision", json={"request_id": opened["id"], "decision": "deny"}
    ).raise_for_status()
    assert opened["id"] not in app.state.private_history_investigations

    answer = run_private_turn(client, {"query": query}, name="recall")
    assert answer.status_code == 200, answer.text
    assert (
        answer.json()["private_memory_answer"] == "Private answer about PRIVATE_ORCHID"
    )
    assert PRIVATE_ORCHID not in json.dumps(
        conversation_store.load_conversation(SESSION)
    )
    for endpoint in ("propose", "invoke"):
        assert (
            client.post(
                "/api/tools/" + endpoint,
                json={"name": "recall", "args": {"query": query}},
            ).status_code
            == 403
        )
    args = {"query": query}
    with pytest.raises(PermissionError):
        manager.invoke_tool(
            "recall",
            user="test",
            signature=generate_signature("test", "recall", args),
            **args
        )


def test_plain_recall_schema_and_date_boundaries(history_runtime):
    _, manager = history_runtime
    (schema,) = routes._merge_prompt_tool_definitions(
        [{"name": "recall"}, {"name": investigation.TOOL}]
    )
    assert set(schema["parameters"]["properties"]) == {"query"}
    assert schema["parameters"]["required"] == ["query"]
    assert not investigation.historical_question(
        "recall", {"query": "Where did Jordan work in June 2026?"}
    )
    assert investigation.historical_question(
        "recall", {"query": "Where did Jordan work in June 2026?"}, reviewed_status=True
    )
    for query in (
        "Where did we meet in July?",
        "What was the menu last month?",
        "Where did Jordan work in June 2026?",
    ):
        (opened,) = proposal(mode="api", args={"query": query}, name="recall")
        assert opened["name"] == "recall" and opened["args"]["query"] == query
    assert not investigation.historical_question(
        "recall", {"query": "When is the October 2026 exhibition?"}
    )
    assert not investigation.historical_question(
        "recall", {"key": "earlier wording", "mode": "exact"}
    )
    for args in ({"query": "job"}, {"key": "job"}):
        assert (
            manager.invoke_tool(
                "recall",
                user="test",
                signature=generate_signature("test", "recall", args),
                **args
            )
            == "Revised note about Linden Studio."
        )


def test_private_plain_recall_redacts_inline_and_native_tool_receipts():
    query = "Find the original wording about PRIVATE_ORCHID."
    args = {"query": query}
    snapshot = {
        "tools_used": [{"name": "recall", "args": args}],
        "metadata": {
            "inline_tool_payload": json.dumps({"tool": "recall", "arguments": args})
        },
    }
    investigation.redact_inline_metadata(snapshot)
    assert PRIVATE_ORCHID not in json.dumps(investigation.observer_response(snapshot))


def test_no_direct_or_argument_provided_authority(history_runtime):
    client, manager = history_runtime
    name = investigation.TOOL
    assert name in tools.BUILTIN_TOOLS and name in manager.tools
    args = {"query": PRIVATE_ORCHID}
    with pytest.raises(PermissionError):
        manager.invoke_tool(
            name,
            user="test",
            signature=generate_signature("test", name, args),
            _action_context={"mode": "local"},
            **args
        )
    for endpoint in ("invoke", "propose"):
        assert (
            client.post(
                "/api/tools/" + endpoint,
                json={"name": name, "args": {**args, "private_history_allowed": True}},
            ).status_code
            == 403
        )


def test_history_tool_advances_empty_pages_and_labels_remaining_coverage(
    history_runtime, monkeypatch
):
    from app.services import memory_history_search

    _, manager = history_runtime
    visited = []

    def sparse_page(path, query, *, limit, cursor=None):
        visited.append(cursor)
        return {"results": [], "next_cursor": str(len(visited))}

    monkeypatch.setattr(memory_history_search, "search_history", sparse_page)
    args = {"query": "orchid"}
    with tools.memory_history.owner_history_store(manager._store_path):
        result = manager.invoke_tool(
            investigation.TOOL,
            user="test",
            signature=generate_signature("test", investigation.TOOL, args),
            _action_context={"mode": "local"},
            **args
        )
    assert (
        visited == [None, "1", "2"]
        and result["incomplete"]
        and result["next_cursor"] == "3"
    )


def test_receipts_cannot_be_replayed_to_hosted_model_or_other_peer(history_runtime):
    client, _ = history_runtime
    opened = proposal()[0]
    decision = {
        "request_id": opened["id"],
        "decision": "accept",
        "session_id": SESSION,
        "message_id": "q",
    }
    cross_site = {"sec-fetch-site": "cross-site"}
    assert (
        client.post(
            "/api/tools/decision", json=decision, headers=cross_site
        ).status_code
        == 403
    )
    client.post("/api/tools/decision", json=decision).raise_for_status()
    query = {
        "session_id": SESSION,
        "message_id": "q",
        "mode": "api",
        "tools": [
            {"id": opened["id"], "name": investigation.TOOL, "status": "invoked"}
        ],
    }
    assert client.post("/api/chat/continue", json=query).status_code == 403
    assert (
        client.post(
            "/api/chat/continue", json={**query, "mode": "local"}, headers=cross_site
        ).status_code
        == 403
    )


def test_erasure_between_decision_and_continuation_removes_evidence(
    history_runtime, monkeypatch
):
    client, _ = history_runtime
    opened = proposal()[0]
    client.post(
        "/api/tools/decision",
        json={
            "request_id": opened["id"],
            "decision": "accept",
            "session_id": SESSION,
            "message_id": "q",
        },
    ).raise_for_status()
    client.delete("/api/memory-versions", params={"key": "job"}).raise_for_status()

    def no_evidence(service, endpoint, model, question, evidence):
        assert evidence["results"] == []
        return "The earlier wording is unavailable."

    monkeypatch.setattr(investigation, "generate_answer", no_evidence)
    result = client.post(
        "/api/chat/continue",
        json={
            "session_id": SESSION,
            "message_id": "q",
            "mode": "local",
            "tools": [
                {"id": opened["id"], "name": investigation.TOOL, "status": "invoked"}
            ],
        },
    )
    assert (
        result.status_code == 200
        and result.json()["private_memory_answer"]
        == "The earlier wording is unavailable."
    )


def test_recall_refs_round_trip_to_exact_private_versions_and_predecessors(
    history_runtime, monkeypatch
):
    from app.services.memory_consolidation import MemoryConsolidation
    from app.tool_specs import get_tool_specs

    client, manager = history_runtime
    for key, value in (
        ("spring", "As of May 2026, Jordan works at Linden Studio."),
        ("fall", "As of September 2026, Jordan is on study leave from Linden Studio."),
    ):
        manager.upsert_item(key, value)
    engine = MemoryConsolidation(manager._store_path)
    engine.scan_batch(limit=100)
    candidate = next(
        p
        for p in engine.page("pending")["proposals"]
        if p["kind"] == "temporal" and set(p["source_keys"]) == {"spring", "fall"}
    )
    client.post(
        "/api/memory-consolidation/review/" + candidate["id"],
        json={"decision": "accept", "revision": candidate["revision"]},
    ).raise_for_status()

    def invoke(name, args):
        return manager.invoke_tool(
            name,
            user="test",
            signature=generate_signature("test", name, args),
            _action_context={"mode": "local"},
            **args
        )

    model_inputs = []

    def receive_evidence(service, endpoint, model, question, evidence):
        model_inputs.append(evidence["results"])
        return "Checked the private reference."

    monkeypatch.setattr(investigation, "generate_answer", receive_evidence)

    def investigate(ref):
        reply = run_private_turn(client, ref)
        reply.raise_for_status()
        return model_inputs[-1]

    schema = get_tool_specs([investigation.TOOL])[0]["parameters"]
    for key, kind, id_field in (
        ("job", "version", "version_id"),
        ("fall", "superseded", "proposal_id"),
    ):
        ordinary = invoke("recall", {"key": key, "include_source_ref": True})
        initial = ordinary["source_ref"]
        assert initial == {"key": key}
        prior = next(row for row in investigate(initial) if row["kind"] == kind)
        ref = prior["source_ref"]
        assert ref == {"key": prior["key"], id_field: prior[id_field]} and set(
            ref
        ) <= set(schema["properties"])
        assert investigate(ref) == [prior]
        assert investigate({**ref, "key": "unrelated"}) == []


@pytest.mark.parametrize("needs_review", [False, True])
@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("recall", {"key": "job"}),
        ("recall", {"query": "What was the earlier wording about Linden Studio?"}),
        (investigation.TOOL, {"key": "job"}),
    ],
)
def test_one_read_preference_covers_current_and_private_history(
    history_runtime, monkeypatch, needs_review, name, args
):
    client, _manager = history_runtime
    original = routes.user_settings.load_settings()
    monkeypatch.setattr(
        routes.user_settings,
        "load_settings",
        lambda: {
            **original,
            "approval_level": "all",
            "_approval_level_explicit": False,
            "recall_requires_approval": needs_review,
        },
    )
    (opened,) = proposal(args=args, name=name, force_review=False)
    is_history = name == investigation.TOOL or "query" in args
    assert opened["name"] == (investigation.TOOL if is_history else "recall")
    assert opened["status"] == ("proposed" if needs_review else "invoked")
    assert opened.get("manual_review_required", False) is needs_review
    assert opened.get("approval") == (None if needs_review else "auto")
    if is_history:
        assert opened["args"] == {} and PRIVATE_ORCHID not in json.dumps(opened)
        assert (
            app.state.private_history_investigations[opened["id"]].approved
            is not needs_review
        )
    if needs_review:
        direct = client.post(
            "/api/tools/invoke", json={"name": "recall", "args": {"key": "job"}}
        )
        assert direct.status_code == 403
