"""A graph follow-up on a memory key requires an owner-local chat and approval."""

import asyncio

import pytest
from app import routes
from app.main import app
from app.tests import test_graph_query_privacy as graph_privacy
from starlette.requests import Request

graph_runtime = graph_privacy.runtime
NOTE_KEY = "field-note-83"
CLAIM_ID = "claim-83-calibration"


def propose_followup(peer, mode):
    graph_privacy.seed_turn()
    request = Request(
        {"type": "http", "app": app, "headers": [], "client": (peer, 7222)}
    )
    [proposal] = asyncio.run(
        routes._register_tool_proposals(
            request,
            tools=[{"name": "graph.query", "args": {"memory_key": NOTE_KEY}}],
            session_id=graph_privacy.SESSION,
            message_id="m1",
            model="synthetic",
            mode=mode,
            default_agent="m1",
            force_tool_review=True,
        )
    )
    return {
        "request_id": proposal["id"],
        "decision": "accept",
        "name": "graph.query",
        "session_id": graph_privacy.SESSION,
        "message_id": "m1",
    }


@pytest.mark.parametrize(
    ("peer", "mode", "allowed"),
    [
        ("127.0.0.1", "local", True),
        ("127.0.0.1", "api", False),
        ("192.168.1.8", "local", False),
    ],
)
def test_memory_key_followup_checks_origin_at_proposal_and_decision(
    graph_runtime, monkeypatch, peer, mode, allowed
):
    client, manager = graph_runtime
    manager.upsert_item(NOTE_KEY, "The calibration plate belongs to field team 83.")
    manager._graph_store.upsert_claim(
        claim_id=CLAIM_ID,
        predicate="equipment_assignment",
        roles=[{"role_name": "team", "value": "field team 83"}],
        source_kind="memory",
        source_ref=NOTE_KEY,
    )
    decision = propose_followup(peer, mode)
    cross_site = {"sec-fetch-site": "cross-site"}
    if allowed:
        blocked = client.post("/tools/decision", json=decision, headers=cross_site)
        assert blocked.status_code == 403 and CLAIM_ID not in blocked.text
    else:
        graph_privacy.forbid_store(monkeypatch)

    response = client.post("/tools/decision", json=decision)
    response.raise_for_status()
    result = response.json()
    if not allowed:
        assert result["status"] == "error" and CLAIM_ID not in response.text
        return

    assert result["status"] == "invoked"
    [claim] = result["result"]["data"]["claims"]
    assert claim["claim_id"] == CLAIM_ID and claim["source_ref"] == NOTE_KEY
    replay = client.post("/tools/decision", json=decision, headers=cross_site)
    assert replay.status_code == 403 and CLAIM_ID not in replay.text
