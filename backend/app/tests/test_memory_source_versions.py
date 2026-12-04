import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from app.base_services import MemoryManager
from app.memory_version_routes import router
from app.utils import memory_store
from app.utils.memory_versions import HistoryKeyUnavailable, MemoryVersions
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def memory_path(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    with sqlite3.connect(path) as db:
        memory_store._ensure_sqlite_schema(db)
    return path


def test_original_wording_and_correction_are_private_and_survive_restart(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    raw = "  Meet tomorrow at the cedar room.  "
    first = manager.upsert_item("room", raw)
    assert first["value"] != raw
    manager.upsert_item("room", first["value"], pinned=True)
    manager.upsert_item("room", "Meet at the birch room.")
    versions = MemoryVersions(memory_path)
    assert [v["value"] for v in versions.page("room")["versions"]] == [
        "Meet at the birch room.",
        raw,
    ]
    with sqlite3.connect(memory_path) as db:
        ciphertext = db.execute(
            "SELECT ciphertext FROM memory_source_versions"
        ).fetchall()
        assert len(ciphertext) == 2
        assert all(
            b"room" not in row[0] and b"Meet" not in row[0] for row in ciphertext
        )
    restarted = MemoryManager({"memory_store_path": memory_path})
    assert restarted.get_item("room", touch=False)["value"] == "Meet at the birch room."
    assert "cedar" not in str(restarted.export_items(for_external=True))
    saved = versions.page("room")["versions"][0]
    assert versions.remove("room", saved["id"]) == {"deleted": 1}
    assert restarted.get_item("room", touch=False)["value"] == saved["value"]
    restarted.delete_item("room")
    assert versions.page("room")["total"] == 0


def test_existing_store_baseline_and_rename_stay_attached(memory_path):
    memory_store.save({"old": {"value": "legacy wording"}}, memory_path)
    manager = MemoryManager({"memory_store_path": memory_path})
    manager.upsert_item("old", "corrected wording")
    versions = MemoryVersions(memory_path)
    rows = versions.page("old")["versions"]
    assert [(x["origin"], x["value"]) for x in rows] == [
        ("as_entered", "corrected wording"),
        ("previously_stored", "legacy wording"),
    ]
    manager.store["new"] = manager.store.pop("old")
    manager._persist(rename=("old", "new"))
    assert versions.page("old")["total"] == 0
    assert versions.page("new")["total"] == 2
    versions.remove("new")
    manager.upsert_item("new", "fresh correction")
    assert [v["value"] for v in versions.page("new")["versions"]] == [
        "fresh correction"
    ]


def test_age_off_and_secret_privacy(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    manager.upsert_item("old", "first")
    manager.upsert_item("old", "later")
    versions = MemoryVersions(memory_path)
    with sqlite3.connect(memory_path) as db:
        db.execute(
            "UPDATE memory_source_versions SET saved_at=? WHERE id=1",
            (time.time() - 10 * 86400,),
        )
    versions.set_retention(7)
    assert versions.page("old")["total"] == 1
    manager.upsert_item("old", "later", sensitivity="secret")
    manager.upsert_item("old", "personal secret", sensitivity="secret")
    assert all(
        x["restricted"] and "value" not in x for x in versions.page("old")["versions"]
    )
    versions.set_retention(0)
    manager.upsert_item("old", "do not retain")
    assert versions.page("old")["total"] == 0
    versions.set_retention(-1)
    manager.upsert_item("ordinary", "keep")
    assert versions.page("ordinary")["versions"][0]["value"] == "keep"


def test_years_of_wording_are_retained_until_an_explicit_policy_or_erasure(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    manager.upsert_item("studio", "first location")
    manager.upsert_item("studio", "current location")
    versions = MemoryVersions(memory_path)
    with sqlite3.connect(memory_path) as db:
        db.execute(
            "UPDATE memory_source_versions SET saved_at=saved_at-? WHERE id=1",
            (4 * 365 * 86400,),
        )
    versions.maintain()
    assert versions.policy()["days"] == -1
    assert [v["origin"] for v in versions.page("studio")["versions"]] == [
        "as_entered",
        "original",
    ]
    app = FastAPI()
    app.state.memory_manager = manager
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    policy = "/api/memory-versions/policy"
    assert client.put(policy, json={"days": 1825}).is_success
    assert versions.page("studio")["total"] == 2
    assert client.put(policy, json={"days": 1095}).is_success
    assert versions.page("studio")["total"] == 1
    versions.set_retention(90)
    restarted = MemoryVersions(memory_path)
    assert restarted.policy()["days"] == 90
    assert restarted.remove("studio")["deleted"] == 1
    assert manager.get_item("studio", touch=False)["value"] == "current location"


def test_distinct_submitted_wording_and_repeat(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    for raw in ["Rock &amp; roll", "Rock & roll", "Rock & roll"]:
        manager.upsert_item("title", "Rock & roll", source_value=raw)
    versions = MemoryVersions(memory_path)
    assert [v["value"] for v in versions.page("title")["versions"]] == [
        "Rock & roll",
        "Rock &amp; roll",
    ]


def test_nested_boolean_to_number_is_a_distinct_source_correction(
    memory_path, monkeypatch
):
    manager = MemoryManager({"memory_store_path": memory_path})
    now = 1_800_000_000
    monkeypatch.setattr(time, "time", lambda: now)
    original = {"label": "choice", "values": [True]}
    corrected = {"label": "choice", "values": [1]}
    manager.upsert_item("choice", original)
    now += 1
    correction = manager.upsert_item("choice", corrected)
    assert correction["wording_updated_at"] == now

    now += 1
    reordered = {"values": [1], "label": "choice"}
    repeat = manager.upsert_item("choice", reordered, source_value=reordered)
    assert repeat["wording_updated_at"] == now - 1
    rows = MemoryVersions(memory_path).page("choice")["versions"]
    assert [v["origin"] for v in rows] == ["as_entered", "original"]
    assert [json.dumps(v["value"], sort_keys=True) for v in rows] == [
        json.dumps(corrected, sort_keys=True),
        json.dumps(original, sort_keys=True),
    ]
    saved = memory_store.load(memory_path)["choice"]["value"]
    assert json.dumps(saved, sort_keys=True) == json.dumps(corrected, sort_keys=True)


def test_independent_managers_preserve_other_sources_and_detect_stale_edits(
    memory_path,
):
    first = MemoryManager({"memory_store_path": memory_path})
    other = MemoryManager({"memory_store_path": memory_path})
    first.upsert_item("room", "cedar")
    other.upsert_item("color", "indigo")
    stale = MemoryManager({"memory_store_path": memory_path})
    first.upsert_item("room", "birch")
    with pytest.raises(memory_store.MemoryWriteConflict):
        stale.upsert_item("room", "maple")
    assert stale.get_item("room", touch=False)["value"] == "birch"
    versions = MemoryVersions(memory_path)
    assert versions.page("color")["total"] == 1
    assert [v["value"] for v in versions.page("room")["versions"]] == ["birch", "cedar"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda val: first.upsert_item("room", val), ["ash", "elm"]))
    rows = versions.page("room")["versions"]
    assert len(rows) == 4
    assert rows[0]["value"] == first.get_item("room", touch=False)["value"]


def test_missing_history_key_rolls_back_the_correction(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    manager.upsert_item("theme", "blue")
    key_path = memory_path.with_name(memory_path.name + ".history.key")
    saved_key = key_path.read_bytes()
    key_path.unlink()
    versions = MemoryVersions(memory_path)
    assert versions.page("theme")["versions"][0]["locked"]
    with pytest.raises(HistoryKeyUnavailable):
        manager.upsert_item("theme", "green")
    assert manager.get_item("theme", touch=False)["value"] == "blue"
    assert memory_store.load(memory_path)["theme"]["value"] == "blue"
    key_path.write_bytes(saved_key)
    manager.upsert_item("theme", "green")
    assert [v["value"] for v in versions.page("theme")["versions"]] == ["green", "blue"]


def test_version_api_is_local_and_erasure_is_scoped(memory_path):
    manager = MemoryManager({"memory_store_path": memory_path})
    manager.upsert_item("key/with/slash", "an original")
    manager.upsert_item("key/with/slash", "a correction")
    app = FastAPI()
    app.state.memory_manager = SimpleNamespace(_store_path=memory_path)
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    url = "/api/memory-versions"
    params = {"key": "key/with/slash"}
    response = client.get(url, params=params)
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["total"] == 2
    first_id = response.json()["versions"][-1]["id"]
    assert client.delete(url, params={**params, "version_id": first_id}).json() == {
        "deleted": 1
    }
    assert client.put(url + "/policy", json={"days": 2}).status_code == 422
    assert client.put(url + "/policy", json={"days": 0}).json() == {"days": 0}
    assert client.get(url, params=params).json()["total"] == 0
    remote = TestClient(app, client=("192.0.2.1", 28000))
    assert remote.get(url, params=params).status_code == 403
    proxy = {"x-float-frontend-proxy": "1"}
    assert client.get(url, params=params, headers=proxy).status_code == 403
    for peer, code in [("::ffff:127.0.0.1", 200), ("192.0.2.123", 403)]:
        assert (
            client.get(
                url, params=params, headers={**proxy, "x-float-frontend-client": peer}
            ).status_code
            == code
        )
