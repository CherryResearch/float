"""Automatic chat recall asks once for the actual evidence in that turn."""

import pytest
from app import routes
from app.main import app
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.utils import conversation_store


@pytest.fixture
def review_runtime(monkeypatch, tmp_path):
    client, _, index, prompts = build_recall_runtime(monkeypatch, tmp_path)
    settings = {"recall_requires_approval": True}
    monkeypatch.setattr(routes.user_settings, "load_settings", lambda: settings.copy())
    monkeypatch.setitem(app.state.config, "data_dir", str(tmp_path))
    wording = "My Runnel gauge is in the amber cabinet."
    client.post(
        "/api/memory/runnel",
        json={"value": wording, "vectorize": True, "sensitivity": "mundane"},
    ).raise_for_status()
    payload = {
        "session_id": "synthetic-review",
        "message_id": "q1",
        "mode": "local",
        "message": "Where is my Runnel gauge?",
        "use_vision_rag": False,
    }
    return client, index, prompts, settings, payload


def preview(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "recall_review_required" and detail["sources"]
    return detail


def choice(receipt, decision="include"):
    return {"id": receipt["review_id"], "decision": decision}


def test_review_precedes_persistence_and_model_and_includes_once(review_runtime):
    client, _, prompts, _, payload = review_runtime
    payload["context"] = {"system_prompt": "Disposable reviewed instructions"}
    receipt = preview(client.post("/api/chat", json=payload))
    assert receipt["message_id"] == "q1" and "amber cabinet" in str(receipt["sources"])
    assert not prompts and not conversation_store.load_conversation(
        payload["session_id"]
    )
    assert (
        routes.llm_service.get_context(payload["session_id"]).system_prompt
        != payload["context"]["system_prompt"]
    )
    response = client.post(
        "/api/chat", json={**payload, "recall_review": choice(receipt)}
    )
    assert response.is_success, response.text
    assert "amber cabinet" in str(prompts[payload["session_id"]])
    assert [
        row["id"] for row in conversation_store.load_conversation(payload["session_id"])
    ] == ["q1:user", "q1"]
    assert (
        client.post(
            "/api/chat", json={**payload, "recall_review": choice(receipt)}
        ).status_code
        == 409
    )


def test_changed_sources_and_turn_cannot_reuse_approval(review_runtime):
    client, _, prompts, _, payload = review_runtime
    receipt = preview(client.post("/api/chat", json=payload))
    approved = {**payload, "recall_review": choice(receipt)}
    for changes in (
        {"message_id": "q2"},
        {"session_id": "other-chat"},
        {"model": "different-model"},
        {"message": "Is the Runnel gauge in my cabinet?"},
        {"mode": "api"},
        {"recall_review": {"id": receipt["review_id"] + "1", "decision": "include"}},
    ):
        other = preview(client.post("/api/chat", json={**approved, **changes}))
        if "recall_review" not in changes:
            assert other["review_id"] != receipt["review_id"]
    client.post(
        "/api/memory/runnel",
        json={
            "value": "My Runnel gauge is in the lilac cabinet.",
            "vectorize": True,
            "sensitivity": "mundane",
        },
    ).raise_for_status()
    refreshed = preview(client.post("/api/chat", json=approved))
    assert (
        "lilac" in str(refreshed["sources"])
        and refreshed["review_id"] != receipt["review_id"]
    )
    assert not prompts
    client.post(
        "/api/chat", json={**payload, "recall_review": choice(refreshed)}
    ).raise_for_status()


def test_omit_does_not_search_again_and_empty_or_disabled_review_sends(
    review_runtime, monkeypatch
):
    client, index, prompts, settings, payload = review_runtime
    receipt = preview(client.post("/api/chat", json=payload))
    with monkeypatch.context() as m:

        def forbidden(*args, **kwargs):
            pytest.fail("Omitted recall searched the index")

        for name in ("query_for_chat", "search_text_candidates"):
            m.setattr(index, name, forbidden)
        client.post(
            "/api/chat", json={**payload, "recall_review": choice(receipt, "omit")}
        ).raise_for_status()
    assert not prompts[payload["session_id"]]
    client.post(
        "/api/chat",
        json={**payload, "session_id": "no-hits", "message": "Tungsten aphelion?"},
    ).raise_for_status()
    assert not prompts["no-hits"]
    settings.update(
        recall_requires_approval=False,
        approval_level="all",
        _approval_level_explicit=True,
    )
    client.post(
        "/api/chat", json={**payload, "session_id": "review-off"}
    ).raise_for_status()
    assert "amber cabinet" in str(prompts["review-off"])


def test_review_never_queries_remote_embedding_backend(review_runtime, monkeypatch):
    client, index, _, _, payload = review_runtime
    index.ingest_text(
        "My Runnel gauge has a private unindexed warranty.",
        {"source": "unindexed-warranty"},
        mirror_vector=False,
    )
    monkeypatch.setattr(index, "_remote_retrieval", lambda: True)

    def remote(*args, **kwargs):
        pytest.fail("Asked remote backend to process a query before approval")

    monkeypatch.setattr(index.backend, "query", remote)

    class RemoteClip:
        embedding_model = "clip:synthetic"

        def _remote_retrieval(self):
            return True

        query = staticmethod(remote)

    monkeypatch.setattr(routes, "_get_clip_rag_service", lambda **kwargs: RemoteClip())
    receipt = preview(
        client.post(
            "/api/chat",
            json={
                **payload,
                "mode": "api",
                "message": "Find the photo of my Runnel gauge.",
                "use_vision_rag": True,
            },
        )
    )
    assert "amber cabinet" in str(receipt["sources"]) and "warranty" not in str(
        receipt["sources"]
    )


def test_peer_preview_omits_protected_sources_even_with_local_model(review_runtime):
    client, index, _, _, payload = review_runtime
    index.ingest_text(
        "My Runnel gauge has a concealed engraving.",
        {
            "source": "engraving-card",
            "title": "Runnel gauge",
            "sensitivity": "protected",
        },
    )
    index.ingest_text(
        "My Runnel gauge has a hidden maker's mark.",
        {"source": "makers-card", "title": "Runnel gauge", "local_only": True},
    )
    owner = preview(client.post("/api/chat", json=payload))
    assert "concealed engraving" in str(owner["sources"]) and "hidden maker" in str(
        owner["sources"]
    )
    peer = preview(
        client.post(
            "/api/chat",
            json={**payload, "recall_review": choice(owner)},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
    )
    assert "amber cabinet" in str(peer["sources"]) and "concealed" not in str(
        peer["sources"]
    )
    assert "hidden maker" not in str(peer["sources"])
    assert owner["review_id"] != peer["review_id"]
