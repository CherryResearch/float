from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def client_for(config):
    from app.routers.voice import router
    from app.services.live.session import LiveSessionService

    app = FastAPI()
    app.state.livekit_service = LiveSessionService(config)
    app.include_router(router, prefix="/api")
    app.include_router(router)
    return TestClient(app)


def test_live_negotiation_preserves_id_and_keeps_project_key_on_server(monkeypatch):
    from app.services.live import openai_live

    sent = []

    def post(url, **kwargs):
        sent.append((url, kwargs))
        return SimpleNamespace(
            status_code=201,
            json=lambda: {
                "session": {"id": "live_123"},
                "transport": {"type": "webrtc", "sdp": "v=0\r\nanswer"},
            },
        )

    monkeypatch.setattr(openai_live.requests, "post", post)
    client = client_for(
        {
            "stream_backend": "gpt-live",
            "api_key": "test-project-key",
            "system_prompt": "Speak briefly.",
            "realtime_base_url": "https://custom-realtime.example",
            "vision_model": "local-gemma",
        }
    )
    description = client.post("/api/voice/connect", json={"identity": "user"}).json()
    assert not sent
    assert description["protocol"] == "openai-live"
    assert description["model"] == "gpt-live-1.1"
    assert not description["runtime"]["supports_visual_input"]
    assert "test-project-key" not in str(description)
    response = client.post("/voice/live/offer", json={"sdp": "v=0\r\noffer"})
    assert response.status_code == 201
    assert response.json() == {"sdp": "v=0\r\nanswer", "session_id": "live_123"}
    [(url, request)] = sent
    assert url == "https://api.openai.com/v1/live/sessions"
    assert request["headers"]["Authorization"] == "Bearer test-project-key"
    assert not request["allow_redirects"]
    assert request["json"]["transport"] == {"type": "webrtc", "sdp": "v=0\r\noffer"}
    session = request["json"]["session"]
    assert "Speak briefly." in session["instructions"]
    assert session["model"] == description["model"]
    assert session["store"] is False
    assert session["delegation"] == {"type": "client"}
    assert set(session["client"]["data_channel"]["allowed_client_events"]) == {
        "session.close",
        "session.commentary.append",
    }


@pytest.mark.parametrize("backend", ["api", "local", "livekit", "unknown"])
def test_stale_offer_never_starts_a_different_provider(monkeypatch, backend):
    from app.services.live import openai_live

    monkeypatch.setattr(
        openai_live.requests,
        "post",
        lambda *a, **kw: pytest.fail("unexpected provider request"),
    )
    client = client_for({"stream_backend": backend, "api_key": "example"})
    assert client.post("/api/voice/live/offer", json={"sdp": "v=0"}).status_code == 409
    if backend == "unknown":
        assert (
            client.post("/voice/connect", json={"identity": "user"}).status_code == 503
        )


def test_live_offer_surfaces_service_failure_without_echoing_credential_or_sdp(
    monkeypatch,
):
    from app.services.live import openai_live

    client = client_for({"stream_backend": "gpt-live", "api_key": "test-project-key"})
    assert client.post("/api/voice/live/offer", json={"sdp": " "}).status_code == 422
    for response in (
        SimpleNamespace(status_code=401, text="private-upstream-error"),
        SimpleNamespace(
            status_code=201, json=lambda: {"session": {"id": "incomplete"}}
        ),
    ):
        monkeypatch.setattr(
            openai_live.requests, "post", lambda *args, **kwargs: response
        )
        failed = client.post("/api/voice/live/offer", json={"sdp": "v=0 private-offer"})
        assert failed.status_code == 503
        assert not any(word in failed.text for word in ("private-", "test-project-key"))


def test_missing_live_credentials_fail_before_a_browser_opens_media(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for backend, expected in [
        ("gpt-live", "OpenAI project key"),
        ("livekit", "LiveKit URL"),
    ]:
        response = client_for({"stream_backend": backend}).post(
            "/voice/connect", json={"identity": "user"}
        )
        assert response.status_code == 503
        assert expected in response.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [b"<html>busy</html>", b"[]", b'{"value":" "}', b'{"client_secret":{"value":42}}'],
)
def test_realtime_connect_reports_malformed_session_response(body, monkeypatch):
    from app.services.live import openai_realtime

    upstream = openai_realtime.requests.Response()
    upstream.status_code = 200
    upstream._content = body
    monkeypatch.setattr(openai_realtime.requests, "post", lambda *a, **kw: upstream)
    client = client_for({"stream_backend": "api", "api_key": "test-project-key"})

    response = client.post("/api/voice/connect", json={"identity": "user"})

    assert response.status_code == 503
    assert "OpenAI Realtime" in response.json()["detail"]


def test_live_tool_catalog_trial_respects_existing_help_permissions(monkeypatch):
    from app import routes
    from app.main import app

    settings = {"tool_policies": {}}
    monkeypatch.setattr(routes.user_settings, "load_settings", lambda: settings)
    client = TestClient(app)
    query = {
        "name": "help",
        "args": {"detail": "names", "max_tools": 6},
        "workflow": "live",
    }
    allowed = client.post("/api/tools/invoke", json=query)
    assert allowed.status_code == 200, allowed.text
    result = allowed.json()["result"]
    assert result["ok"]
    names = result["data"]["tools"]
    assert 0 < len(names) <= 6
    assert all(isinstance(name, str) for name in names)
    settings["tool_policies"]["help"] = {"workflow": "both", "approval": "high"}
    assert client.post("/api/tools/invoke", json=query).status_code == 403
