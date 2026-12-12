"""Exercise Maya runtime controls against synthetic metadata and transports only."""

import copy
import json
import sys
from pathlib import Path

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.routers.maya_runtime import router  # noqa: E402
from app.services import maya_runtime_service as service  # noqa: E402


@pytest.fixture(autouse=True)
def log_context():
    """No backend runtime or user session data is used by these tests."""
    yield


@pytest.fixture
def transport(monkeypatch):
    class Transport:
        def __init__(self):
            self.calls = []
            self.headers = {}
            self.trust_env = True
            self.responses = {
                "/v1/status": {
                    "service": "maya",
                    "model": "inkling-2-mini",
                    "activity": {"in_flight": 0},
                    "machine": {
                        "gpu": {
                            "name": "Test GPU",
                            "used_mib": 4096,
                            "total_mib": 8192,
                            "util_pct": 5,
                        },
                        "ram": {"used_gib": 12.5, "total_gib": 32},
                    },
                    "requests": [{"prompt": "never return this synthetic prompt"}],
                },
                "/health": {
                    "status": "ok",
                    "model": "inkling-2-mini",
                    "model_label": "Inkling Mini",
                    "unloaded": False,
                    "version": "1.1.84",
                    "defaults": {"temperature": 1.0, "reasoning_effort": "high"},
                },
                "/api/context": {
                    "context": 32768,
                    "min": 4096,
                    "max": 262144,
                    "reload": None,
                },
                "/settings": {"defaults": {"temperature": 0.6, "max_tokens": 4096}},
                "/api/version": {"version": "0.0.0-maya"},
                "/v1/models": {
                    "data": [{"id": "inkling-2-mini", "status": {"value": "loaded"}}]
                },
            }

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def request(self, method, url, **kwargs):
            assert self.trust_env is False
            assert kwargs["allow_redirects"] is False
            self.calls.append((method, url, kwargs, dict(self.headers)))
            path = "/" + url.split("://", 1)[1].split("/", 1)[1]
            if method == "POST":
                if path == "/models/unload":
                    self.responses["/health"]["unloaded"] = True
                    self.responses["/v1/models"]["data"][0]["status"][
                        "value"
                    ] = "unloaded"
                elif path == "/models/load":
                    self.responses["/health"]["unloaded"] = False
                    self.responses["/v1/models"]["data"][0]["status"][
                        "value"
                    ] = "loaded"
                elif path == "/api/context":
                    reload = {
                        "state": "waiting",
                        "from": 32768,
                        "to": kwargs["json"]["max_context"],
                    }
                    self.responses["/api/context"]["reload"] = reload
                    return self.response({"reload": reload}, 202)
                else:
                    pytest.fail(f"Unexpected mutation: {path}")
                return self.response({"model": "inkling-2-mini"})
            payload = self.responses[path]
            if isinstance(payload, Exception):
                raise payload
            if isinstance(payload, tuple):
                return self.response(payload[1], payload[0])
            return self.response(payload)

        @staticmethod
        def response(payload, code=200):
            response = requests.Response()
            response.status_code = code
            response._content = json.dumps(copy.deepcopy(payload)).encode()
            return response

    instance = Transport()
    monkeypatch.setattr(service.requests, "Session", lambda: instance)
    return instance


@pytest.fixture
def client(transport):
    app = FastAPI()
    app.state.config = {"server_url": "http://127.0.0.1:18000/v1"}
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_status_returns_filtered_metadata_and_effective_reference_defaults(
    client, transport
):
    response = client.get("/api/llm/maya/status")
    assert response.status_code == 200
    data = response.json()
    assert data["provider"] == "maya" and data["supported"] is True
    assert data["model"] == "inkling-2-mini" and data["loaded"] is True
    assert data["defaults"] == {
        "temperature": 0.6,
        "reasoning_effort": "high",
        "max_tokens": 4096,
    }
    assert data["defaults_scope"] == "server_reference"
    assert data["capabilities"] == {
        "load_unload": True,
        "context_length": True,
        "sampling": False,
    }
    assert data["resources"]["gpu"][0]["used_bytes"] == 4096 * 1024**2
    assert data["resources"]["system"]["used_bytes"] == 12.5 * 1024**3
    assert "synthetic prompt" not in response.text
    assert "requests" not in data and "last_timings" not in data
    assert all(call[0] == "GET" for call in transport.calls)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v1",
        "http://169.254.169.254/v1",
        "http://127.0.0.1.example.com/v1",
        "http://user:secret@127.0.0.1:18000/v1",
        "file:///anything",
        "http://127.0.0.1:18000/tenant/v1",
        "http://127.0.0.1:18000/v1?token=secret",
        "http://127.0.0.1:18000/v1#fragment",
        "http://192.168.50.2:18000/v1",
        "http://[fe80::1%25test]:18000/v1",
    ],
)
def test_untrusted_or_ambiguous_targets_are_never_contacted(client, transport, url):
    response = client.get("/api/llm/maya/status", params={"server_url": url})
    assert response.json()["supported"] is False
    response = client.post("/api/llm/maya/unload", json={"server_url": url})
    assert response.status_code == 400
    assert transport.calls == []


def test_localhost_is_pinned_and_saved_private_server_is_supported(transport):
    assert service.maya_runtime({}, "http://localhost:18000/v1")["supported"] is True
    assert transport.calls[0][1] == "http://127.0.0.1:18000/v1/status"
    transport.calls.clear()
    selected = "http://192.168.50.2:18000/v1"
    assert service.maya_runtime({"server_url": selected})["supported"] is True
    assert transport.calls[0][1] == "http://192.168.50.2:18000/v1/status"


def test_only_matching_preset_credentials_are_forwarded(transport, monkeypatch):
    monkeypatch.setenv("MAYA_TEST_KEY", "synthetic-secret")
    cfg = {
        "server_presets": [
            {
                "id": "custom-maya",
                "name": "Maya",
                "base_url": "http://127.0.0.1:18000/v1",
                "api_key_env": "MAYA_TEST_KEY",
            }
        ]
    }
    result = service.maya_runtime(cfg, "http://127.0.0.1:18000/v1", "custom-maya")
    assert transport.calls[0][3] == {"Authorization": "Bearer synthetic-secret"}
    assert "synthetic-secret" not in json.dumps(result)


@pytest.mark.parametrize(
    "status",
    [
        (302, {}),
        (404, {}),
        {"service": "other", "model": "inkling-2-mini"},
        requests.Timeout(),
    ],
)
def test_redirects_missing_endpoints_and_non_maya_identity_never_enable_controls(
    client, transport, status
):
    transport.responses["/v1/status"] = status
    result = client.get("/api/llm/maya/status").json()
    assert result["supported"] is False
    assert not any(result["capabilities"].values())
    assert client.post("/api/llm/maya/load", json={}).status_code >= 400
    assert all(call[0] == "GET" for call in transport.calls)


def test_mismatched_health_identity_is_not_managed(client, transport):
    transport.responses["/health"]["model"] = "different-model"
    assert client.post("/api/llm/maya/load", json={}).status_code == 409
    assert all(call[0] == "GET" for call in transport.calls)


@pytest.mark.parametrize("action", ["load", "unload"])
def test_explicit_load_and_unload_use_current_model_and_refresh(
    client, transport, action
):
    transport.responses["/health"]["unloaded"] = action == "load"
    response = client.post(f"/api/llm/maya/{action}", json={"model": "inkling-2-mini"})
    assert response.status_code == 200
    assert response.json()["loaded"] is (action == "load")
    writes = [call for call in transport.calls if call[0] == "POST"]
    assert len(writes) == 1
    assert writes[0][1] == f"http://127.0.0.1:18000/models/{action}"
    assert writes[0][2]["json"] == {"model": "inkling-2-mini"}


def test_context_change_reports_async_reload_without_claiming_completion(
    client, transport
):
    response = client.post("/api/llm/maya/context", json={"context_length": 16384})
    assert response.status_code == 200
    result = response.json()
    assert result["accepted"] is True and result["busy"] is True
    assert result["context_length"] == 32768
    assert result["context"]["reload"] == {
        "state": "waiting",
        "from": 32768,
        "to": 16384,
        "error": None,
    }
    writes = [call for call in transport.calls if call[0] == "POST"]
    assert writes[0][2]["json"] == {"max_context": 16384}


@pytest.mark.parametrize(
    "payload",
    [
        {"context_length": 1024},
        {"context_length": 500000},
        {"context_length": True},
        {"context_length": 4096.5},
    ],
)
def test_invalid_context_is_rejected_before_mutation(client, transport, payload):
    assert client.post("/api/llm/maya/context", json=payload).status_code in {400, 422}
    assert all(call[0] == "GET" for call in transport.calls)


def test_busy_runtime_and_model_changes_are_not_mutated(client, transport):
    assert (
        client.post("/api/llm/maya/unload", json={"model": "stale-model"}).status_code
        == 409
    )
    transport.responses["/v1/status"]["activity"]["in_flight"] = 1
    assert client.post("/api/llm/maya/unload", json={}).status_code == 409
    assert all(call[0] == "GET" for call in transport.calls)


def test_disabled_model_management_and_unavailable_resources_are_honest(
    client, transport
):
    transport.responses["/api/version"] = (404, {})
    transport.responses["/v1/status"]["machine"] = {}
    data = client.get("/api/llm/maya/status").json()
    assert data["supported"] is True
    assert data["capabilities"]["load_unload"] is False
    assert data["resources"] == {
        "gpu": [],
        "system": {"used_bytes": None, "total_bytes": None},
    }
    assert client.post("/api/llm/maya/unload", json={}).status_code == 409
    assert all(call[0] == "GET" for call in transport.calls)


def test_sampling_changes_cannot_accidentally_modify_shared_server_defaults(
    client, transport
):
    response = client.post(
        "/api/llm/maya/context", json={"context_length": 16384, "temperature": 0.4}
    )
    assert response.status_code == 422
    assert transport.calls == []


def test_unexpected_engine_exit_is_not_reported_as_ready(client, transport):
    transport.responses["/v1/models"] = {"data": []}
    # Maya health remains ok/unloaded=false after an unexpected engine exit.
    data = client.get("/api/llm/maya/status").json()
    assert data["supported"] is True and data["reachable"] is True
    assert data["loaded"] is False and data["status"] == "stopped"
    assert "engine is stopped" in data["last_error"]


def test_unavailable_inventory_reports_unknown_liveness(client, transport):
    transport.responses["/v1/models"] = requests.Timeout()
    data = client.get("/api/llm/maya/status").json()
    assert data["supported"] is True
    assert data["loaded"] is None and data["status"] == "unknown"
    assert data["capabilities"]["load_unload"] is False
    assert "Could not verify" in data["last_error"]


def test_optional_settings_failure_keeps_runtime_available(client, transport):
    transport.responses["/settings"] = (404, {})
    data = client.get("/api/llm/maya/status").json()
    assert data["supported"] is True and data["loaded"] is True
    assert data["defaults"] == {"temperature": 1.0, "reasoning_effort": "high"}
    assert data["defaults_scope"] == "model_reference"
