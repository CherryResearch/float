import sys
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

CATALOG_TEMPLATE = {
    "provider": "livekit",
    "models": {
        "speech": {"api": "api", "local": "local"},
        "vision": {"api": "api", "local": "local"},
        "llm": {"api": "api", "local": "local"},
    },
}


@pytest.fixture(autouse=True)
def add_backend_to_sys_path():
    backend_dir = Path(__file__).resolve().parents[2]
    backend_dir = str(backend_dir)
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)


def write_catalog(tmp_path: Path, provider: str) -> Path:
    data = CATALOG_TEMPLATE.copy()
    data["provider"] = provider
    path = tmp_path / f"{provider}.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def create_client() -> TestClient:
    from api.live import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_session_negotiation(monkeypatch, tmp_path):
    catalog = write_catalog(tmp_path, "pipecat")
    monkeypatch.setenv("MODEL_CATALOG_PATH", str(catalog))
    client = create_client()
    resp = client.post("/live/session")
    assert resp.status_code == 200
    assert resp.json()["provider"] == "pipecat"


@pytest.mark.parametrize("provider", ["livekit", "pipecat", "unrecognized"])
def test_prototype_reports_catalog_only_and_closes_media_routes(
    monkeypatch, tmp_path, provider
):
    catalog = write_catalog(tmp_path, provider)
    monkeypatch.setenv("MODEL_CATALOG_PATH", str(catalog))
    client = create_client()
    status = client.post("/live/session").json()
    assert status["provider"] == provider
    assert status["status"] == "catalog_only"
    assert client.post("/live/image").status_code == 410
    assert client.post("/live/worker-event", json={"event": "speak"}).status_code == 410
    with client.websocket_connect("/live/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1008


def test_pipecat_health_check_reports_unreachable_local_model(monkeypatch, tmp_path):
    import config

    path = tmp_path / "voice.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "provider": "pipecat",
                "models": {
                    "llm": {"local": "http://localhost:8000"},
                    "speech": {"local": "whisper"},
                },
                "defaults": {"voice": {"stt": "local", "llm": "local", "tts": "local"}},
            }
        )
    )
    monkeypatch.setenv("MODEL_CATALOG_PATH", str(path))
    monkeypatch.setattr(config, "_endpoint_is_healthy", lambda *args, **kwargs: False)
    client = create_client()
    assert client.post("/live/session").json()["readiness"]["voice"]["ready"]
    probed = client.post("/live/session?check_health=true").json()["readiness"]["voice"]
    assert not probed["ready"]
    assert probed["missing"] == ["llm"]
