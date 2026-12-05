"""End-to-end checks that a current supporting note reaches the right local turn."""

import pytest
from app import routes, tools
from app.main import app
from app.services.memory_consolidation import MemoryConsolidation
from app.services.recall_ranking import add_supporting_source
from app.tests.test_auto_recall_quality import build_recall_runtime


@pytest.fixture
def reviewed_program(monkeypatch, tmp_path):
    client, manager, _, captured = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    monkeypatch.setitem(app.state._state, "tool_data_policies", {})
    monkeypatch.setitem(app.state.config, "rag_chat_top_k", 2)
    for key, value in {
        "earlier-shift": "As of May 2025, Ellis works at Gull Wharf.",
        "dock-note": "As of October 2025, Ellis is on leave from Gull Wharf to attend Larch Design.",
        "course-note": "As of October 2025, Ellis is enrolled in Larch Design.",
        "term-note": "The Larch Design program ends in August 2028.",
    }.items():
        client.post(
            "/api/memory/" + key, json={"value": value, "vectorize": True}
        ).raise_for_status()
    store = MemoryConsolidation(manager._store_path)
    store.scan_batch()
    proposals = [p for p in store.page()["proposals"] if p.get("temporal")]
    program = next(p for p in proposals if p["temporal"]["review_on"] == "2028-08")
    employment = next(p for p in proposals if "earlier-shift" in p["source_keys"])
    return client, captured, program, employment


def test_accepted_link_supplies_traceable_current_note_to_auto_chat(reviewed_program):
    client, captured, proposal, employment = reviewed_program
    endpoint = "/api/memory-consolidation/review/" + proposal["id"]

    def ask(session, mode="local", headers=None):
        response = client.post(
            "/api/chat",
            headers=headers,
            json={
                "mode": mode,
                "message": "Gull Wharf",
                "session_id": session,
                "message_id": "q",
                "use_rag": True,
                "use_vision_rag": False,
            },
        )
        response.raise_for_status()
        return response.json()["metadata"]["rag"]["matches"]

    assert [r["source_ref"]["key"] for r in ask("before")] == ["earlier-shift"]
    client.post(
        "/api/memory-consolidation/review/" + employment["id"],
        json={"decision": "accept", "revision": employment["revision"]},
    ).raise_for_status()
    assert [r["source_ref"]["key"] for r in ask("employment-only")] == ["dock-note"]
    client.post(
        endpoint, json={"decision": "accept", "revision": proposal["revision"]}
    ).raise_for_status()
    matches = ask("after")
    assert [r["source_ref"]["key"] for r in matches] == ["dock-note", "term-note"]
    assert matches[1]["metadata"]["retrieved_via"] == "supporting_source"
    assert matches[1]["id"] == client.get("/api/memory/term-note").json()["rag_doc_id"]
    assert 'source_ref={"key":"term-note"}' in captured["after"][0]
    assert "August 2028" in captured["after"][0]
    assert "Ellis works at Gull Wharf" not in captured["after"][0]
    assert proposal["id"] not in str(matches)
    for other in (
        ask("hosted", "api"),
        ask("remote", headers={"sec-fetch-site": "cross-site"}),
    ):
        assert [r["source_ref"]["key"] for r in other] == ["dock-note"]
    client.post(endpoint, json={"decision": "reopen"}).raise_for_status()
    assert [r["source_ref"]["key"] for r in ask("reopened")] == ["dock-note"]


def test_tool_decision_cannot_grant_a_remote_origin_the_owner_graph(
    reviewed_program, monkeypatch
):
    client, _, program, employment = reviewed_program
    for proposal in (employment, program):
        client.post(
            "/api/memory-consolidation/review/" + proposal["id"],
            json={"decision": "accept", "revision": proposal["revision"]},
        ).raise_for_status()
    monkeypatch.setattr(
        routes.llm_service,
        "generate",
        lambda *args, **kw: {
            "text": "",
            "tools_used": [{"name": "recall", "args": {"key": "dock-note"}}],
            "metadata": {},
        },
    )
    monkeypatch.setattr(routes, "approval_allows_auto_for_tool", lambda *args: False)
    remote = {"sec-fetch-site": "cross-site"}
    for session, origin, deciding, expected in (
        ("owner", {}, {}, True),
        ("remote-proposal", remote, {}, False),
        ("remote-decision", {}, remote, False),
    ):
        reply = client.post(
            "/api/chat",
            headers=origin,
            json={
                "mode": "local",
                "message": "Recall the dock note",
                "session_id": session,
                "message_id": "q",
                "use_rag": False,
                "use_vision_rag": False,
            },
        )
        reply.raise_for_status()
        event = reply.json()["tools_used"][0]
        decision = client.post(
            "/api/tools/decision",
            headers=deciding,
            json={
                "request_id": event["id"],
                "decision": "accept",
                "name": "recall",
                "session_id": session,
                "message_id": "q",
            },
        )
        decision.raise_for_status()
        result = decision.json()["result"]["data"]
        assert result["source_ref"] == {"key": "dock-note"}
        assert ("supporting_source" in result) is expected
        if expected:
            assert result["supporting_source"]["source_ref"] == {"key": "term-note"}


def test_support_preserves_recall_limit_and_stronger_independent_hit():
    a = {"text": "Harbor printing", "metadata": {"memory_key": "a"}}
    b = {"text": "Harbor printing letterpress", "metadata": {"memory_key": "b"}}
    support = {
        "anchor_ref": {"key": "a"},
        "source_ref": {"key": "c"},
        "excerpt": "September term.",
    }
    assert add_supporting_source([a], support, 1, "September term") == [a]
    assert add_supporting_source([a, b], support, 2, "printing letterpress") == [a, b]
    assert (
        add_supporting_source([a, b], support, 2, "September term")[1]["metadata"][
            "memory_key"
        ]
        == "c"
    )
