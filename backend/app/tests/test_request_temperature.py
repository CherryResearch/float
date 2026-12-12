"""Per-request sampling validation and preservation across reasoning fallback."""

import pytest
from pydantic import ValidationError


@pytest.fixture
def request_type(request):
    from app.models import ChatRequest
    from app.routes import ChatContinueRequest, GenerateRequest

    return {
        "chat": (ChatRequest, {"message": "synthetic check"}),
        "continue": (
            ChatContinueRequest,
            {"session_id": "synthetic", "message_id": "synthetic"},
        ),
        "generate": (GenerateRequest, {"prompt": "synthetic check"}),
    }[request.param]


@pytest.mark.parametrize(
    "request_type", ["chat", "continue", "generate"], indirect=True
)
@pytest.mark.parametrize("value", [-0.1, 2.1, float("inf"), float("nan"), True, "0.4"])
def test_temperature_rejects_invalid_values(request_type, value):
    schema, required = request_type
    with pytest.raises(ValidationError):
        schema(**required, temperature=value)


@pytest.mark.parametrize(
    "request_type", ["chat", "continue", "generate"], indirect=True
)
@pytest.mark.parametrize("value", [None, 0, 0.7, 2])
def test_temperature_accepts_default_and_finite_range(request_type, value):
    schema, required = request_type
    assert schema(**required, temperature=value).temperature == value


def test_temperature_survives_workflow_reasoning_fallback_and_zero_is_explicit():
    from app.routes import _reasoning_generation_kwargs

    assert "temperature" not in _reasoning_generation_kwargs(
        None, model="inkling-2-mini"
    )
    first = _reasoning_generation_kwargs(
        None, model="inkling-2-mini", temperature=0, max_output_tokens=512
    )
    fallback = _reasoning_generation_kwargs(
        "high", model="inkling-2-mini", temperature=0, max_output_tokens=512
    )
    assert first["temperature"] == fallback["temperature"] == 0
    assert first["output_token_limit"] == fallback["output_token_limit"] == 512
    assert "reasoning" in fallback
