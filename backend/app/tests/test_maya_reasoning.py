"""The selected built-in Maya endpoint distinguishes named none from numeric zero."""

import copy
import json

import pytest
from app.base_services import LLMService
from app.routes import _apply_reasoning_response_metadata, _reasoning_generation_kwargs
from app.server_presets import TINKER_OPENAI_BASE_URL

MAYA_URL = "http://127.0.0.1:18000/v1"


@pytest.fixture(autouse=True)
def log_context():
    # These fixtures exercise serialization only, without saving synthetic chats.
    yield


@pytest.mark.parametrize(
    "thinking,expected",
    [
        ("none", "none"),
        ("off", "none"),
        ("disabled", "none"),
        (0.0, 0.0),
        ("0.0", 0.0),
        ("high", "high"),
    ],
)
@pytest.mark.parametrize(
    "lane", ["maya", "tinker", "custom", "unselected", "mismatched", "override", "api"]
)
def test_named_none_is_only_adapted_for_selected_builtin_maya(
    monkeypatch, thinking, expected, lane
):
    config = {
        "server_url": MAYA_URL,
        "server_preset_id": "maya-inkling-local",
        "api_key": "synthetic-key",
    }
    overrides = {}
    mode = "server"
    if lane == "tinker":
        config.update(server_url=TINKER_OPENAI_BASE_URL, server_preset_id="tinker")
    elif lane == "custom":
        config.update(
            server_url="http://127.0.0.1:18001/v1",
            server_preset_id="custom-maya",
            server_presets=[
                {
                    "id": "custom-maya",
                    "name": "Other Maya",
                    "provider": "maya",
                    "base_url": "http://127.0.0.1:18001/v1",
                }
            ],
        )
    elif lane == "unselected":
        config["server_preset_id"] = ""
    elif lane == "mismatched":
        config["server_url"] = "http://127.0.0.1:1234/v1"
    elif lane == "override":
        overrides["server_url"] = "http://127.0.0.1:1234/v1"
    elif lane == "api":
        mode = "api"
        config["api_url"] = "https://api.example.invalid/v1/chat/completions"
    captured = []

    class Response:
        status_code = 200
        headers = {}
        text = json.dumps({"choices": [{"message": {"content": "Synthetic answer"}}]})

        def raise_for_status(self):
            pass

        def json(self):
            return json.loads(self.text)

    def post(url, **kwargs):
        captured.append(kwargs["json"])
        return Response()

    monkeypatch.setattr("app.base_services.http_session.post", post)
    monkeypatch.setattr(
        "requests.sessions.Session.request",
        lambda *args, **kwargs: pytest.fail(
            "No extra network probes during generation"
        ),
    )
    model = (
        "tinker://synthetic/sampler_weights/inkling"
        if lane == "tinker"
        else "inkling-2-mini"
    )
    controls = _reasoning_generation_kwargs(thinking, model=model)
    original = copy.deepcopy(controls)
    result = LLMService(mode=mode, config=config).generate(
        "Synthetic request", model=model, **controls, **overrides
    )
    wire_effort = expected if lane == "maya" else original["reasoning"]["effort"]
    assert len(captured) == 1
    assert captured[0]["reasoning_effort"] == wire_effort
    assert type(captured[0]["reasoning_effort"]) is type(wire_effort)
    assert controls == original
    _apply_reasoning_response_metadata(result, controls["reasoning"])
    assert result["metadata"]["reasoning"]["effective_effort"] == wire_effort
    assert (
        result["metadata"]["reasoning"]["requested_effort"]
        == original["reasoning"]["requested_effort"]
    )
