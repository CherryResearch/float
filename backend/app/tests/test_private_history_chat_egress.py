"""Only the ordinary chat notice can reach copied or paired conversations."""

import io
import json
import zipfile

from app.tests.test_private_memory_investigation import PRIVATE_ORCHID, SESSION
from app.tests.test_private_memory_investigation import (
    history_runtime as private_history_runtime,
)
from app.tests.test_private_memory_investigation import run_private_turn
from app.utils import device_registry

history_runtime = private_history_runtime


def test_private_answer_does_not_enter_chat_exports_copies_or_paired_sync(
    history_runtime, monkeypatch, tmp_path
):
    client, _manager = history_runtime
    monkeypatch.setattr(device_registry, "DEVICES_PATH", tmp_path / "devices.json")
    response = run_private_turn(client)
    assert response.is_success, response.text
    payload = response.json()
    private = payload.pop("private_memory_answer")
    assert PRIVATE_ORCHID in private
    assert PRIVATE_ORCHID not in json.dumps(payload)
    notice = payload["message"]
    assert notice
    assert response.headers.get("cache-control") == "no-store"

    source = f"/conversations/{SESSION}"
    other_device = {
        "x-float-frontend-proxy": "1",
        "x-float-frontend-client": "192.168.1.25",
    }
    for route in (source, f"/history/{SESSION}", f"{source}/export?format=json"):
        result = client.get(route, headers=other_device)
        assert result.is_success, result.text
        assert notice in result.text
        assert PRIVATE_ORCHID not in result.text

    copied = client.post(
        "/conversations/compact/write",
        json={
            "conversation_id": SESSION,
            "keep_last": 1,
            "summary_mode": "deterministic",
            "target_conversation_id": "history-copy",
        },
    )
    assert copied.is_success, copied.text
    assert PRIVATE_ORCHID not in copied.text
    after_copy = client.get("/conversations/history-copy/export?format=json")
    assert after_copy.is_success, after_copy.text
    assert notice in after_copy.text
    assert PRIVATE_ORCHID not in after_copy.text
    archive = client.get("/conversations/export-all?format=json")
    assert archive.is_success
    with zipfile.ZipFile(io.BytesIO(archive.content)) as exported:
        assert f"{SESSION}.json" in exported.namelist()
        assert all(
            PRIVATE_ORCHID.encode() not in exported.read(name)
            for name in exported.namelist()
        )

    register = client.post(
        "/devices/register",
        json={
            "public_key": "synthetic-history-peer",
            "name": "history peer",
            "capabilities": {"requested_scopes": ["sync"], "paired_via_offer": True},
        },
    )
    assert register.is_success, register.text
    device_id = register.json()["device"]["id"]
    token = client.post(
        "/devices/token",
        json={
            "public_key": "synthetic-history-peer",
            "device_id": device_id,
            "scopes": ["sync"],
        },
    )
    assert token.is_success, token.text
    assert client.post("/user-settings", json={"sync_visible_on_lan": True}).is_success
    peer = {
        "Authorization": "Bearer " + token.json()["token"],
        "x-forwarded-for": "192.168.1.25",
    }
    snapshot = client.post(
        "/sync/export", json={"sections": ["conversations"]}, headers=peer
    )
    assert snapshot.is_success, snapshot.text
    assert SESSION in [r["name"] for r in snapshot.json()["sections"]["conversations"]]
    assert notice in snapshot.text
    assert PRIVATE_ORCHID not in snapshot.text
