import json

import pytest
from app.base_services import LLMService, ModelContext


class Response:
    status_code = 200
    headers = {}

    def __init__(self):
        self.text = json.dumps({"choices": [{"message": {"content": "Saved result."}}]})

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.text)


@pytest.mark.parametrize("requested_mode", ["server", "api"])
def test_inference_keeps_its_transport_when_shared_mode_changes(
    monkeypatch, requested_mode
):
    """Another request can change the shared default while context is prepared."""
    service = LLMService(
        mode=requested_mode,
        config={
            "server_url": "http://127.0.0.1:18000/v1",
            "api_url": "https://provider.invalid/v1/chat/completions",
            "api_key": "synthetic-key",
            "server_presets": [],
        },
    )
    context = ModelContext(
        messages=[{"role": "user", "content": "Use the completed tool result."}]
    )
    calls = []

    def get_context(_session_id):
        service.mode = "api" if requested_mode == "server" else "server"
        return context

    def post(url, **kwargs):
        calls.append((url, kwargs["json"]))
        return Response()

    monkeypatch.setattr(service, "get_context", get_context)
    monkeypatch.setattr("app.base_services.http_session.post", post)
    result = service.generate(
        [], context=context, session_id="mode-race-fixture", model="inkling-2-mini"
    )

    expected = (
        "http://127.0.0.1:18000/v1/chat/completions"
        if requested_mode == "server"
        else "https://provider.invalid/v1/chat/completions"
    )
    assert calls[0][0] == expected
    assert "mode" not in calls[0][1]
    assert result["text"] == "Saved result."


def test_explicit_request_mode_does_not_mutate_shared_default(monkeypatch):
    service = LLMService(
        mode="api",
        config={
            "server_url": "http://127.0.0.1:18000/v1",
            "api_url": "https://provider.invalid/v1/chat/completions",
            "api_key": "synthetic-key",
            "server_presets": [],
        },
    )
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs["json"]))
        return Response()

    monkeypatch.setattr("app.base_services.http_session.post", post)
    result = service.generate(
        "Continue from the completed tool.", mode="server", model="inkling-2-mini"
    )

    assert calls[0][0] == "http://127.0.0.1:18000/v1/chat/completions"
    assert "mode" not in calls[0][1]
    assert service.mode == "api"
    assert result["text"] == "Saved result."
