import json
import sqlite3
import time

from app.base_services import MemoryManager
from app.memory_version_routes import router
from app.services import memory_history_search
from app.services.memory_consolidation import MemoryConsolidation
from app.services.memory_history_search import search_history
from app.utils.memory_versions import MemoryVersions
from fastapi import FastAPI
from fastapi.testclient import TestClient


def collect(path, query=None, **kwargs):
    rows = []
    cursor = None
    for _ in range(30):
        page = search_history(
            path, query, workspace_profiles=[], cursor=cursor, **kwargs
        )
        rows.extend(page["results"])
        cursor = page["next_cursor"]
        if cursor is None:
            return rows
    raise AssertionError("History search did not finish")


def test_search_superseded_requires_approval_and_live_evidence_policy(tmp_path):
    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    store = MemoryConsolidation(path)
    manager.upsert_item("may", "As of May 2020, Lena works at Rowan Studio.")
    manager.upsert_item(
        "september", "As of September 2020, Lena is on leave from Rowan Studio."
    )
    store.scan_batch(limit=20)
    [proposal] = [p for p in store.page()["proposals"] if p["kind"] == "temporal"]
    assert collect(path, "Employment") == []
    store.decide(proposal["id"], "accept")
    [old] = collect(path, "EMPLOYMENT", key="may")
    assert old == {
        "kind": "superseded",
        "proposal_id": proposal["id"],
        "source_ref": {"key": "may", "proposal_id": proposal["id"]},
        "key": "may",
        "value": manager.get_item("may", touch=False)["value"],
        "subject": "Lena",
        "relation": "Employment",
        "target": "Rowan Studio",
        "previous": "Active",
        "previous_from": "2020-05",
        "superseded_on": "2020-09",
    }
    assert collect(path, "Employment", key="september") == [old]
    assert (
        collect(path, "Employment", allow_source=lambda k, item: k != "september") == []
    )
    store.decide(proposal["id"], "reopen")
    assert collect(path, "Employment") == []
    store.decide(proposal["id"], "accept")
    manager.archive_item("september")
    assert collect(path, "Employment") == []


def test_cursor_reaches_older_wording_after_empty_page_and_excludes_later_writes(
    tmp_path, monkeypatch
):
    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    manager.upsert_item("desk", "Café workroom")
    manager.upsert_item("desk", "CAFÉ kiosk")
    manager.upsert_item("desk", "New desk")
    manager.upsert_item("desk", "Changed desk")
    monkeypatch.setattr(memory_history_search, "SCAN_BUDGET", 2)
    monkeypatch.setattr(
        memory_history_search, "load_workspace_state", lambda: ([], "", [])
    )
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.memory_manager = manager
    url = "/api/memory-versions/search"
    payload = {"query": "café", "key": "desk", "limit": 1}
    client = TestClient(app)
    assert (
        client.post(
            url, json=payload, headers={"x-forwarded-for": "192.0.2.1"}
        ).status_code
        == 403
    )
    with sqlite3.connect(path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        response = client.post(url, json=payload)
    assert response.headers["cache-control"] == "no-store"
    page = response.json()
    assert page["results"] == [] and page["next_cursor"]
    manager.upsert_item("desk", "Newer café at the bend")
    cursor = page["next_cursor"]
    for change in ({"query": "other"}, {"key": "another"}, {"cursor": "broken"}):
        assert (
            client.post(url, json={**payload, "cursor": cursor, **change}).status_code
            == 400
        )
    found = []
    while cursor:
        page = client.post(url, json={**payload, "cursor": cursor}).json()
        found.extend((r["value"], r["origin"]) for r in page["results"])
        cursor = page["next_cursor"]
    assert found == [("CAFÉ kiosk", "as_entered"), ("Café workroom", "original")]
    with sqlite3.connect(path) as db:
        tokens = db.execute("SELECT ciphertext FROM memory_source_versions").fetchall()
        assert all(b"workroom" not in token for (token,) in tokens)
        assert not any(
            "search" in name for (name,) in db.execute("SELECT name FROM sqlite_master")
        )
    versions = MemoryVersions(path)
    versions.remove("desk", 1)
    assert collect(path, "workroom") == []
    manager.delete_item("desk")
    assert collect(path, "café") == []


def test_current_key_reaches_its_approved_chain_and_exact_owner_references(tmp_path):
    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    store = MemoryConsolidation(path)
    for key, person, project, month, editor in (
        ("start", "Oli", "Acorn", 1, "Vim"),
        ("middle", "Oli", "Acorn", 2, "Helix"),
        ("end", "Oli", "Acorn", 3, "Zed"),
        ("other-start", "Ren", "Acorn", 1, "Emacs"),
        ("other-end", "Ren", "Acorn", 2, "Kate"),
        ("west-start", "Oli", "West", 1, "Eclipse"),
        ("west-end", "Oli", "West", 2, "Nano"),
    ):
        manager.upsert_item(
            key,
            {
                "subject": person,
                "relation": "Editor",
                "target": project,
                "value": editor,
                "as_of": f"2020-0{month}",
                "supersedes": True,
            },
        )
    store.scan_batch(limit=20)
    for p in store.page()["proposals"]:
        if p["kind"] == "temporal":
            store.decide(p["id"], "accept")
    results = collect(path, key="end", limit=1)
    prior = {r["key"]: r for r in results if r["kind"] == "superseded"}
    assert set(prior) == {"middle", "start"}
    assert collect(path, "Vim", key="end") == [prior["start"]]
    [current_wording] = [r for r in results if r["kind"] == "version"]
    assert current_wording["key"] == "end"
    assert collect(path, key="end", version_id=current_wording["version_id"]) == [
        current_wording
    ]
    assert collect(path, key="middle", version_id=current_wording["version_id"]) == []
    ref = prior["start"]["proposal_id"]
    assert collect(path, key="start", proposal_id=ref) == [prior["start"]]
    assert collect(path, **prior["start"]["source_ref"]) == [prior["start"]]
    assert collect(path, **current_wording["source_ref"]) == [current_wording]
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.memory_manager = manager
    client = TestClient(app)
    endpoint = "/api/memory-versions/search"
    assert client.post(endpoint, json=prior["start"]["source_ref"]).json()[
        "results"
    ] == [prior["start"]]
    listed = client.get("/api/memory-versions", params={"key": "end"}).json()[
        "versions"
    ][0]
    assert client.post(endpoint, json=listed["source_ref"]).json()["results"] == [
        current_wording
    ]
    assert client.post(endpoint, json={}).status_code == 400
    assert (
        client.post(
            endpoint,
            json={
                "key": "end",
                "proposal_id": ref,
                "version_id": current_wording["version_id"],
            },
        ).status_code
        == 400
    )
    assert collect(path, key="end", proposal_id=ref) == []
    assert (
        collect(path, "Vim", key="end", allow_source=lambda k, _: k != "middle") == []
    )
    manager.archive_item("middle")
    assert collect(path, "Vim", key="end") == []
    assert collect(path, key="start", proposal_id=ref) == []
    MemoryVersions(path).remove("end", current_wording["version_id"])
    assert collect(path, key="end", version_id=current_wording["version_id"]) == []


def test_later_public_correction_does_not_publish_captured_protected_wording(tmp_path):
    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    manager.upsert_item("address", "The violet gate", sensitivity="protected")
    manager.upsert_item("address", "Central post office", sensitivity="mundane")
    assert collect(path, "violet") == []
    assert [r["value"] for r in collect(path, "central")] == ["Central post office"]
    # The owner retains existing manual management access and can erase this version.
    versions = MemoryVersions(path)
    [first] = [
        row
        for row in versions.page("address")["versions"]
        if row["origin"] == "original"
    ]
    assert first["value"] == "The violet gate"
    assert versions.remove("address", first["id"])["deleted"] == 1


def test_archived_excluded_locked_expired_and_workspace_private_are_omitted(tmp_path):
    path = tmp_path / "memory.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    for key in (
        "visible",
        "blocked",
        "hidden",
        "locked",
        "secret",
        "archive",
        "older",
        "space",
    ):
        manager.upsert_item(key, f"private-match {key}")
    with sqlite3.connect(path) as db:
        for key, metadata in {
            "hidden": {"rag_excluded": True},
            "secret": {"sensitivity": "secret"},
            "archive": {"archived": True},
            "space": {"source_sync_namespace": "private-room"},
        }.items():
            db.execute(
                "UPDATE memories SET payload=json_patch(payload,?) WHERE key=?",
                (json.dumps(metadata), key),
            )
        db.execute(
            "UPDATE memory_source_versions SET restricted=1 WHERE memory_key='blocked'"
        )
        db.execute(
            "UPDATE memory_source_versions SET ciphertext=? WHERE memory_key='locked'",
            (b"invalid",),
        )
        db.execute(
            "UPDATE memory_source_versions SET saved_at=? WHERE memory_key='older'",
            (time.time() - 40 * 86400,),
        )
        db.execute("INSERT OR REPLACE INTO memory_version_policy VALUES(1,7)")
    profiles = [
        {"id": "room", "namespace": "private-room", "privacy_mode": "protected"}
    ]
    page = search_history(path, "private-match", workspace_profiles=profiles)
    assert [r["key"] for r in page["results"]] == ["visible"]
    path.with_name(path.name + ".history.key").unlink()
    assert (
        search_history(path, "private-match", workspace_profiles=profiles)["results"]
        == []
    )
