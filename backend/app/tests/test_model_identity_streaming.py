import json

import pytest
from app.base_services import LLMService
from app.utils.model_identity import model_identities_match, normalize_model_identity


class StreamingResponse:
    status_code = 200
    encoding = "utf-8"

    def __init__(self, chunks, *, stop_after_chunks=False, close_raises=False):
        self.chunks = chunks
        self.stop_after_chunks = stop_after_chunks
        self.close_raises = close_raises
        self.chunks_read = 0
        self.close_calls = 0

    def raise_for_status(self):
        pass

    def iter_lines(self, decode_unicode=False):
        for chunk in self.chunks:
            self.chunks_read += 1
            yield f"data: {json.dumps(chunk)}".encode("utf-8")
        if self.stop_after_chunks:
            raise AssertionError("The rejected stream must not be read again")
        yield b"data: [DONE]"

    def close(self):
        self.close_calls += 1
        if self.close_raises:
            raise OSError("Synthetic close failure")


@pytest.fixture
def stream_harness(monkeypatch):
    monkeypatch.setattr(
        "app.base_services.log_llm_server_event", lambda *_a, **_k: None
    )

    def run(response, *, mode="server", model="gpt-oss-20b", generate=False):
        requests_sent = []
        events = []

        def post(url, **kwargs):
            requests_sent.append((url, kwargs))
            assert kwargs.get("stream") is True
            return response

        monkeypatch.setattr("app.base_services.http_session.post", post)
        service = LLMService(
            mode=mode,
            config={
                "server_url": "http://example.invalid/v1",
                "server_presets": [],
                "openai_provider_transport": "http",
                "openai_responses_ws_enabled": False,
            },
        )
        if generate:
            result = service.generate(
                "Synthetic streaming check",
                model=model,
                stream_consumer=events.append,
                stream_message_id="message-1",
                session_id="synthetic-stream",
            )
        else:
            result = service._consume_streaming_response(
                "http://example.invalid/v1/chat/completions",
                headers={},
                payload={"model": model, "stream": True},
                session_id="synthetic-stream",
                stream_consumer=events.append,
                stream_message_id="message-1",
            )
        return result, events, requests_sent

    return run


@pytest.mark.parametrize("close_raises", [False, True])
def test_mismatched_server_stream_stops_before_output_without_retry(
    stream_harness, close_raises
):
    response = StreamingResponse(
        [
            {
                "model": "mistral:7b",
                "choices": [
                    {
                        "delta": {
                            "content": "Wrong model answer",
                            "reasoning_content": "Wrong model thought",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        }
                    }
                ],
            }
        ],
        stop_after_chunks=True,
        close_raises=close_raises,
    )

    result, events, requests_sent = stream_harness(response, generate=True)

    assert len(requests_sent) == 1
    assert response.chunks_read == 1
    assert response.close_calls == 1
    assert events == []
    assert result["text"].startswith("Model mismatch: requested '")
    assert result["thought"] == ""
    assert result["thought_trace"] == []
    assert result["tools_used"] == []
    metadata = result["metadata"]
    assert metadata["status"] == "error"
    assert metadata["category"] == "model_mismatch"
    assert metadata["model_mismatch"] is True
    assert metadata["model_requested"] == requests_sent[0][1]["json"]["model"]
    assert metadata["model_received"] == "mistral:7b"
    assert "warning" not in metadata


@pytest.mark.parametrize("outer_model", [None, "openai/gpt-oss-20b"])
def test_nested_response_identity_is_checked_before_any_output(
    stream_harness, outer_model
):
    chunk = {
        "type": "response.completed",
        "response": {"model": "mistral:7b", "output_text": "Wrong answer"},
    }
    if outer_model:
        chunk["model"] = outer_model
    response = StreamingResponse([chunk], stop_after_chunks=True)

    result, events, requests_sent = stream_harness(response)

    assert result["metadata"]["model_received"] == "mistral:7b"
    assert result["metadata"]["category"] == "model_mismatch"
    assert events == []
    assert len(requests_sent) == 1
    assert response.close_calls == 1


@pytest.mark.parametrize("initial_model", [None, "openai/gpt-oss-20b"])
def test_late_mismatched_identity_stops_the_current_chunk(
    stream_harness, initial_model
):
    first_chunk = {"choices": [{"delta": {"content": "Earlier output"}}]}
    if initial_model:
        first_chunk["model"] = initial_model
    response = StreamingResponse(
        [
            first_chunk,
            {
                "model": "mistral:7b",
                "choices": [{"delta": {"content": "Do not emit this"}}],
            },
        ],
        stop_after_chunks=True,
    )

    result, events, _ = stream_harness(response)

    assert [event["content"] for event in events if event["type"] == "content"] == [
        "Earlier output"
    ]
    assert result["metadata"]["category"] == "model_mismatch"
    assert "Earlier output" not in result["text"]
    assert response.chunks_read == 2
    assert response.close_calls == 1


@pytest.mark.parametrize(
    ("requested", "received"),
    [
        ("gpt-oss-20b", "openai/gpt-oss-20b"),
        ("gpt-oss-20b", "gpt-oss-20b-Q4_K_M"),
        ("lmstudio", "mistral:7b"),
        ("gpt-oss-20b", "lmstudio"),
        (None, "mistral:7b"),
        ("gpt-oss-20b", None),
    ],
)
def test_stream_preserves_alias_and_unspecified_identity_compatibility(
    stream_harness, requested, received
):
    chunk = {"choices": [{"delta": {"content": "Answer"}, "finish_reason": "stop"}]}
    if received:
        chunk["model"] = received
    response = StreamingResponse([chunk])

    result, events, requests_sent = stream_harness(response, model=requested)

    assert result["text"] == "Answer"
    assert result["metadata"].get("category") != "model_mismatch"
    assert [event["content"] for event in events if event["type"] == "content"] == [
        "Answer"
    ]
    assert len(requests_sent) == 1


def test_api_stream_keeps_provider_alias_warning_behavior(stream_harness):
    response = StreamingResponse(
        [
            {"model": "gpt-5.1", "choices": [{"delta": {"content": "Hello"}}]},
            {"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]},
        ]
    )

    result, events, _ = stream_harness(response, mode="api", model="chat-latest")

    assert result["text"] == "Hello world"
    assert result["metadata"]["model_mismatch"] is True
    assert result["metadata"]["warning"].startswith("Model mismatch:")
    assert result["metadata"].get("status") != "error"
    assert len([event for event in events if event["type"] == "content"]) == 2
    assert response.close_calls == 0


def test_shared_identity_comparison_keeps_existing_route_semantics():
    assert normalize_model_identity(" server/lmstudio ") == ""
    assert model_identities_match("gpt-oss-20b", "OPENAI/gpt-oss-20b-Q4_K_M")
    assert not model_identities_match("gpt-oss-20b", "mistral:7b")
    assert not model_identities_match("lmstudio", "lmstudio")
