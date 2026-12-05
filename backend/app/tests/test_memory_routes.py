import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    backend_dir = Path(__file__).resolve().parents[2]
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    data_root = tmp_path / "data_root"
    monkeypatch.setenv("FLOAT_DATA_DIR", str(data_root))

    from app import routes
    from app.main import app

    monkeypatch.setattr(routes.subprocess, "Popen", lambda *_args, **_kwargs: None)
    return TestClient(app)


def test_memory_list_can_include_archived_items_on_demand(client):
    create_resp = client.post(
        "/memory/archived-note",
        json={
            "value": "remember this archived note",
            "importance": 1.0,
        },
    )
    assert create_resp.status_code == 200

    archive_resp = client.post(
        "/memory/archived-note/archive",
        json={"archived": True},
    )
    assert archive_resp.status_code == 200

    default_resp = client.get("/memory", params={"detailed": True})
    assert default_resp.status_code == 200
    default_keys = {item["key"] for item in default_resp.json()["items"]}
    assert "archived-note" not in default_keys

    archived_resp = client.get(
        "/memory",
        params={"detailed": True, "include_archived": True},
    )
    assert archived_resp.status_code == 200
    archived_items = {item["key"]: item for item in archived_resp.json()["items"]}
    assert "archived-note" in archived_items
    assert archived_items["archived-note"]["pruned_at"] is not None
    assert "last_accessed_at" in archived_items["archived-note"]


def test_private_memory_list_marks_held_sources_without_modifying_or_exporting_them(
    client, tmp_path, monkeypatch
):
    from app.base_services import MemoryManager
    from app.services.memory_consolidation import MemoryConsolidation
    from app.utils import memory_store

    path = tmp_path / "dated.sqlite3"
    manager = MemoryManager({"memory_store_path": path})
    monkeypatch.setattr(client.app.state, "memory_manager", manager)
    manager.upsert_item("may", "As of May 2020, Lena works at Rowan Studio.")
    manager.upsert_item("july", "As of July 2020, Lena is on leave from Rowan Studio.")
    manager.upsert_item("unrelated", "Mugs are in the cabinet.")
    graph = MemoryConsolidation(path)
    graph.scan_batch(limit=20)
    [job] = [p for p in graph.page()["proposals"] if p["kind"] == "temporal"]

    def held(**options):
        response = client.get("/api/memory?detailed=true", **options)
        assert response.is_success, response.text
        return {
            r["key"]: r["recall_selection"]
            for r in response.json()["items"]
            if "recall_selection" in r
        }

    assert held() == {"july": "pending"}
    graph.decide(job["id"], "accept")
    before = memory_store.load(path)
    assert held() == {"may": "superseded"}
    assert (
        client.get("/api/memory?detailed=true").headers["cache-control"] == "no-store"
    )
    assert (
        held(
            headers={
                "x-float-frontend-proxy": "1",
                "x-float-frontend-client": "192.168.1.33",
            }
        )
        == {}
    )
    exported = client.get("/api/memory?detailed=true&for_external=true")
    assert exported.is_success and "recall_selection" not in exported.text
    assert memory_store.load(path) == before


def test_memory_search_matches_normalized_key_and_hint(client):
    create_resp = client.post(
        "/memory/tea_party-story",
        json={
            "value": "Assorted notes",
            "importance": 1.0,
            "hint": "Tea party ideas",
        },
    )
    assert create_resp.status_code == 200

    search_resp = client.post(
        "/api/memory/search",
        json={"query": "tea party story", "limit": 10},
    )
    assert search_resp.status_code == 200
    results = search_resp.json()["results"]
    assert any(item["key"] == "tea_party-story" for item in results)


def test_text_edit_and_archive_restore_survive_restart(tmp_path, monkeypatch):
    import time

    from app import routes
    from app.base_services import MemoryManager
    from app.services import rag_provider
    from fastapi import FastAPI

    # Exercise the real HTTP handlers with a recording retrieval index.
    class Index:
        def __init__(self):
            self.documents = {}
            self.available = True

        def ingest_text(self, text, metadata, *, mirror_vector):
            if not self.available:
                raise RuntimeError("offline")
            source = metadata["source"]
            if mirror_vector:
                self.documents[source] = (text, metadata)
            return source

        def delete_source(self, source):
            self.documents.pop(source, None)

        delete_retrieval_mirror = delete_source

    index = Index()
    monkeypatch.setattr(routes, "_get_rag_service", lambda: index)
    monkeypatch.setattr(rag_provider, "get_rag_service", lambda **kwargs: index)
    monkeypatch.setattr(routes.user_settings, "load_settings", lambda: {})
    config = {"memory_store_path": str(tmp_path / "memory.sqlite3")}
    application = FastAPI()
    application.include_router(routes.router, prefix="/api")
    application.state.memory_manager = MemoryManager(config)
    client = TestClient(application)
    url = "/api/memory/reading-room"
    review_at = time.time() + 86400
    decay_at = review_at + 3600
    response = client.post(
        url,
        json={
            "value": "Use Cedar.",
            "lifecycle": "prunable",
            "review_at": review_at,
            "decay_at": decay_at,
            "vectorize": True,
            "create_only": True,
        },
    )
    assert response.status_code == 200
    assert (
        client.post(url, json={"value": "overwrite", "create_only": True}).status_code
        == 409
    )
    edited = client.post(url, json={"value": "Use Birch."}).json()
    assert (edited["lifecycle"], edited["review_at"], edited["decay_at"]) == (
        "prunable",
        review_at,
        decay_at,
    )
    source = "memory:reading-room"
    assert "Birch" in index.documents[source][0]
    assert client.post(url + "/exclude", json={"value": True}).status_code == 200
    assert client.post(url + "/archive", json={"archived": True}).status_code == 200
    assert source not in index.documents
    assert client.get(url).status_code == 404
    application.state.memory_manager = MemoryManager(config)
    index.available = False
    partial = client.post(url + "/archive", json={"archived": False}).json()
    assert partial["retrieval_warning"]
    assert not partial["vectorize"]
    index.available = True
    restored = client.post(url + "/archive", json={"archived": False}).json()
    assert restored["vectorize"] and restored["rag_excluded"]
    text, metadata = index.documents[source]
    assert "Birch" in text and metadata["rag_excluded"]
    assert restored["review_at"] == review_at and restored["decay_at"] == decay_at
    assert client.get(url).json()["value"] == "Use Birch."
    assert client.post(url + "/memorize", json={"value": False}).status_code == 200
    assert client.post(url + "/archive", json={"archived": True}).status_code == 200
    assert not client.post(url + "/archive", json={"archived": False}).json()[
        "vectorize"
    ]
    assert source not in index.documents
