"""Exercise memory-backed graph retrieval at the local chat model boundary."""

import json

import pytest
from app import routes
from app.main import app
from app.services.recall_ranking import merge_graph_memory_matches
from app.tests.test_auto_recall_quality import build_recall_runtime
from fastapi import HTTPException


@pytest.fixture
def field_kit(monkeypatch, tmp_path):
    client, manager, service, prompts = build_recall_runtime(monkeypatch, tmp_path)
    monkeypatch.setitem(app.state._state, "action_history_service", None)
    monkeypatch.setitem(app.state.config, "rag_chat_top_k", 1)
    for key, label, wording in (
        ("slip-8", "Tern Lantern", "The amber case is in drawer four."),
        ("slip-3", "Tern Landing", "The slate case is in drawer two."),
    ):
        client.post(
            f"/api/memory/{key}", json={"value": wording, "vectorize": True}
        ).raise_for_status()
        result = client.post(
            "/api/graph",
            json={
                "nodes": [
                    {"ref": "project", "node_type": "project", "canonical_name": label}
                ],
                "claims": [
                    {
                        "predicate": "field_kit",
                        "roles": [{"role_name": "project", "node_ref": "project"}],
                        "source_kind": "memory",
                        "source_ref": key,
                    }
                ],
            },
        )
        result.raise_for_status()
        assert result.json()["status"] == "ok"

    def ask(session, *, mode="local", headers=None, **options):
        response = client.post(
            "/api/chat",
            headers=headers,
            json={
                "mode": mode,
                "session_id": session,
                "message_id": "q",
                "use_vision_rag": False,
                "message": "Where should I look for the equipment for Tern Lantern?",
                **options,
            },
        )
        response.raise_for_status()
        return response.json()["metadata"].get("rag", {})

    return client, manager, service, prompts, ask


def test_graph_name_is_a_route_to_the_citable_current_note(field_kit):
    client, _, _, prompts, ask = field_kit
    [hit] = ask("alias")["matches"]
    assert hit["source_ref"] == {"key": "slip-8"}
    assert hit["id"] == client.get("/api/memory/slip-8").json()["rag_doc_id"]
    assert hit["metadata"]["retrieved_via"] == "graph"
    assert "embedding_model" not in hit["metadata"]
    assert "_memory_source_revision" not in json.dumps(hit)
    assert (
        "amber case" in prompts["alias"][0] and "slate case" not in prompts["alias"][0]
    )
    assert 'source_ref={"key":"slip-8"}' in prompts["alias"][0]
    assert not ask("hosted", mode="api")["matches"]
    assert not ask("cross-site", headers={"sec-fetch-site": "cross-site"})["matches"]
    assert not ask("disabled", use_text_rag=False).get("matches")

    client.post(
        "/api/memory/slip-8",
        json={"value": "The green case has moved.", "vectorize": True},
    ).raise_for_status()
    assert not ask("corrected")["matches"]


@pytest.mark.parametrize("failure", ["index", "service"])
def test_index_failure_still_allows_eligible_graph_source(
    field_kit, monkeypatch, failure
):
    _, _, service, prompts, ask = field_kit

    def broken(*args, **kwargs):
        if failure == "service":
            raise HTTPException(status_code=503, detail="test service unavailable")
        raise RuntimeError("test index unavailable")

    if failure == "service":
        monkeypatch.setattr(routes, "_get_rag_service", broken)
    else:
        monkeypatch.setattr(service, "query_for_chat", broken)
    result = ask("index-down")
    [hit] = result["matches"]
    assert result["unavailable_sources"] == ["text_index"]
    assert hit["source_ref"] == {"key": "slip-8"}
    assert "amber case" in prompts["index-down"][0]


def test_same_source_found_by_graph_and_index_occupies_one_slot():
    direct = {
        "id": "native-chunk",
        "text": "Mallow Point",
        "score": 1.0,
        "metadata": {"source": "memory:key-7#chunk:0"},
    }
    graph = {
        "id": "native-doc",
        "text": "Mallow Point",
        "score": 1.0,
        "metadata": {"memory_key": "key-7", "retrieved_via": "graph"},
    }
    other = {"id": "article", "text": "Another place", "score": 0.4}
    assert merge_graph_memory_matches("Mallow Point", [direct, other], [graph]) == [
        direct,
        other,
    ]


def test_stale_vector_cannot_use_embedded_graph_payload_as_source_wording(
    monkeypatch, tmp_path
):
    client, _, service, prompts = build_recall_runtime(monkeypatch, tmp_path)
    value = {
        "text": "Keep the gloves dry.",
        "graph_nodes": [{"canonical_name": "Ember Heron"}],
    }
    client.post(
        "/api/memory/gloves", json={"value": value, "vectorize": True}
    ).raise_for_status()
    old_hit = {
        "id": "old-doc",
        "text": json.dumps(value),
        "score": 1.0,
        "metadata": {"memory_key": "gloves", "source": "memory:gloves"},
    }
    monkeypatch.setattr(service, "query_for_chat", lambda *a, **kw: [old_hit])
    for tag, query in (("label", "Ember Heron"), ("wording", "gloves")):
        response = client.post(
            "/api/chat",
            json={
                "mode": "local",
                "session_id": tag,
                "message_id": "q",
                "message": query,
                "use_vision_rag": False,
            },
        )
        response.raise_for_status()
        matches = response.json()["metadata"]["rag"]["matches"]
        if tag == "label":
            assert not matches
        else:
            assert [item["text"] for item in matches] == [value["text"]]
            assert "Ember Heron" not in prompts[tag][0]
