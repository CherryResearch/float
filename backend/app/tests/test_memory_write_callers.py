"""Snapshot writers must never restore or purge a concurrent user's source."""

import sqlite3
import time
from types import SimpleNamespace

import pytest
from app import tasks
from app.base_services import MemoryManager
from app.services import action_history_service, instance_sync_service
from app.utils import memory_store
from app.utils.memory_versions import MemoryVersions


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "memory.sqlite3"
    with sqlite3.connect(path) as db:
        memory_store._ensure_sqlite_schema(db)
    monkeypatch.setenv("FLOAT_MEMORY_FILE", str(path))
    manager = MemoryManager({"memory_store_path": path})
    manager.upsert_item("target", "original")
    return path, manager


@pytest.mark.parametrize("operation", ["merge", "delete", "undo"])
def test_unrelated_source_and_versions_survive_interleaved_write(
    store, monkeypatch, operation
):
    path, manager = store
    previous_load = memory_store.load
    sync = instance_sync_service.InstanceSyncService()
    history = action_history_service.ActionHistoryService(
        {"data_dir": str(path.parent)}
    )
    monkeypatch.setattr(action_history_service.memory_tools, "_MANAGER", manager)

    def read_then_add(*args, **kwargs):
        original = previous_load(*args, **kwargs)
        monkeypatch.setattr(memory_store, "load", previous_load)
        manager.upsert_item("new-key", "save concurrently")
        return original

    monkeypatch.setattr(memory_store, "load", read_then_add)
    if operation == "merge":
        assert (
            sync._merge_memories([{"key": "target", "payload": {"value": "merged"}}])[
                "applied"
            ]
            == 1
        )
        assert previous_load(path)["target"]["value"] == "merged"
    elif operation == "delete":
        assert sync._delete_section_items("memories", ["target"])["deleted"] == 1
        assert "target" not in previous_load(path)
        assert MemoryVersions(path).page("target")["total"] == 0
    else:
        history._apply_item_snapshot(
            {"resource_id": "target", "section": "memories"},
            {"payload": {"value": "restored"}},
        )
        # Editing immediately after Undo uses the committed baseline.
        manager.upsert_item("target", "next correction")
        assert previous_load(path)["target"]["value"] == "next correction"
    assert previous_load(path)["new-key"]["value"] == "save concurrently"
    assert (
        MemoryVersions(path).page("new-key")["versions"][0]["value"]
        == "save concurrently"
    )


def test_rehydrate_reports_conflict_without_overwriting_new_value(store, monkeypatch):
    path, manager = store
    manager.update_item_fields("target", {"vectorize": True})
    monkeypatch.setattr(tasks, "_resolve_memory_store_path", lambda: path)

    def ingest_then_correct(*args, **kwargs):
        manager.upsert_item("target", "corrected meanwhile")
        return "indexed-old-value"

    monkeypatch.setattr(tasks, "try_ingest_text", ingest_then_correct)
    result = tasks.rehydrate_memories.run()
    assert result == {
        "reindexed": 0,
        "scanned": 1,
        "attempted": 1,
        "error": "write_conflict",
    }
    assert memory_store.load(path)["target"]["value"] == "corrected meanwhile"
    assert MemoryVersions(path).page("target")["total"] == 2


@pytest.mark.parametrize("writer", ["manager", "sync"])
def test_same_timestamp_typed_source_edit_rejects_a_stale_delete(
    store, monkeypatch, writer
):
    path, manager = store
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)
    manager.upsert_item("typed", {"choices": [True]})
    previous = memory_store.load(path)
    corrected = {"choices": [1]}
    if writer == "manager":
        manager.upsert_item("typed", corrected)
    else:
        row = {**previous["typed"], "value": corrected}
        sync = instance_sync_service.InstanceSyncService()
        assert sync._merge_memories([{"key": "typed", "payload": row}])["applied"] == 1

    current = memory_store.load(path)["typed"]
    assert current["updated_at"] == previous["typed"]["updated_at"]
    assert type(current["value"]["choices"][0]) is int
    stale = dict(previous)
    del stale["typed"]
    with pytest.raises(memory_store.MemoryWriteConflict):
        memory_store.save(stale, path, previous=previous)
    assert memory_store.load(path)["typed"]["value"] == corrected


def test_sync_delete_retries_index_cleanup_after_the_source_is_gone(store, monkeypatch):
    path, _manager = store
    outcomes = iter([OSError("offline"), True, False])

    def delete_source(_self, source):
        assert source == "memory:target"
        assert "target" not in memory_store.load(path)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(
        instance_sync_service.knowledge_store_module.KnowledgeStore,
        "delete_source",
        delete_source,
    )
    sync = instance_sync_service.InstanceSyncService()
    assert sync._delete_section_items("memories", ["target"])["partial_ids"] == [
        "target"
    ]
    assert sync._delete_section_items("memories", ["target"])["deleted_ids"] == [
        "target"
    ]
    assert sync._delete_section_items("memories", ["target"])["skipped_ids"] == [
        "target"
    ]


def test_rehydrate_only_indexes_eligible_legacy_values(store, monkeypatch):
    path, manager = store
    rows = memory_store.load(path)
    rows.update(
        legacy="eligible",
        archive={"value": "archived", "archived": True},
        gone={"value": "pruned", "pruned_at": time.time()},
        expired={"value": "no longer current", "decay_at": time.time() - 1},
        hidden={"value": "excluded", "rag_excluded": True},
        private={"value": "protected wording", "sensitivity": "protected"},
        secret={"value": "secret wording", "sensitivity": "secret"},
        blocked={"value": "workspace policy", "source_sync_namespace": "blocked"},
    )
    memory_store.save(rows, path)
    monkeypatch.setattr(tasks, "_resolve_memory_store_path", lambda: path)
    monkeypatch.setattr(
        tasks,
        "workspace_item_exclusion_reason",
        lambda **kw: kw["namespace"] == "blocked",
    )
    ingested = []

    def ingest(value, metadata):
        ingested.append((value, metadata["source"], metadata["kind"]))
        return "document"

    monkeypatch.setattr(tasks, "try_ingest_text", ingest)
    assert not rows["target"]["vectorize"]
    assert tasks.rehydrate_memories.run() == {"scanned": len(rows), "reindexed": 1}
    assert ingested == [("eligible", "memory:legacy", "memory")]
    assert memory_store.load(path)["legacy"]["rag_doc_id"] == "document"


@pytest.mark.parametrize("payload", ['"legacy"', "legacy"])
def test_edit_legacy_sqlite_scalar_uses_the_same_baseline_as_load(store, payload):
    path, _manager = store
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO memories(key, payload) VALUES(?, ?)", ("old", payload))
    previous = memory_store.load(path)
    assert previous["old"] == {"value": "legacy"}
    edited = dict(previous, old={"value": "corrected"})
    memory_store.save(edited, path, previous=previous, source_edit=("old", "corrected"))
    assert [v["value"] for v in MemoryVersions(path).page("old")["versions"]] == [
        "corrected",
        "legacy",
    ]


def test_undo_rejects_a_newer_source(store, monkeypatch):
    path, manager = store
    expected = {"payload": memory_store.load(path)["target"]}
    manager.upsert_item("target", "new decision")
    history = action_history_service.ActionHistoryService(
        {"data_dir": str(path.parent)}
    )
    with pytest.raises(memory_store.MemoryWriteConflict):
        history._apply_item_snapshot(
            {"section": "memories", "resource_id": "target"},
            None,
            expected_memory=expected,
        )
    assert memory_store.load(path)["target"]["value"] == "new decision"
    assert MemoryVersions(path).page("target")["total"] == 2


@pytest.mark.parametrize(
    "operation",
    ["archive", "archive_upsert", "sweep", "fields", "rename", "memorize_off"],
)
def test_stale_manager_keeps_current_index_and_refreshes_its_source(
    store, monkeypatch, operation
):
    from app import routes

    path, manager = store
    expiry = time.time() + 3600
    manager.upsert_item(
        "target", "original", lifecycle="prunable", review_at=expiry, decay_at=expiry
    )
    manager.update_item_fields("target", {"vectorize": True, "rag_doc_id": "target"})
    winner = MemoryManager({"memory_store_path": path})
    winner.upsert_item("target", "updated on another worker", lifecycle="evergreen")
    cleaned = []
    monkeypatch.setattr(
        manager, "_drop_vector_record", lambda *a, **kw: cleaned.append(a)
    )
    monkeypatch.setattr(
        routes,
        "_get_rag_service",
        lambda: SimpleNamespace(delete_source=cleaned.append),
    )
    with pytest.raises(memory_store.MemoryWriteConflict):
        if operation == "archive":
            manager.archive_item("target")
        elif operation == "archive_upsert":
            manager.upsert_item("target", "stale correction", archived=True)
        elif operation == "sweep":
            manager.sweep_lifecycle(now=expiry + 1)
        elif operation == "fields":
            manager.update_item_fields("target", {"vectorize": False})
        elif operation == "rename":
            manager.rename_item("target", "other")
        else:
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(memory_manager=manager))
            )
            routes._forget_memory_key(request, "target")
    assert not cleaned
    assert (
        manager.get_item("target", touch=False)["value"] == "updated on another worker"
    )
    assert manager.store["target"]["vectorize"]
    assert "other" not in manager.store
    assert MemoryVersions(path).page("target")["total"] == 2


def test_index_cleanup_waits_for_save_and_rename_retains_source_versions(
    store, monkeypatch
):
    path, manager = store
    manager.update_item_fields("target", {"vectorize": True, "rag_doc_id": "target"})
    cleanups = []

    def after_commit(key, **kwargs):
        cleanups.append((key, memory_store.load(path)))

    monkeypatch.setattr(manager, "_drop_vector_record", after_commit)
    with monkeypatch.context() as failed:

        def reject_save(*args, **kwargs):
            raise OSError("disk full")

        failed.setattr(memory_store, "save", reject_save)
        with pytest.raises(OSError):
            manager.archive_item("target")
        assert manager.store["target"]["pruned_at"] is None
        assert manager.store["target"]["vectorize"]
        assert not cleanups
    renamed, reindex = manager.rename_item("target", "renamed")
    assert reindex and not renamed["vectorize"]
    key, state_at_cleanup = cleanups.pop()
    assert key == "target" and "target" not in state_at_cleanup
    assert state_at_cleanup["renamed"]["value"] == "original"
    assert MemoryVersions(path).page("renamed")["versions"][0]["value"] == "original"
    manager.update_item_fields("renamed", {"vectorize": True})
    manager.archive_item("renamed")
    key, state_at_cleanup = cleanups.pop()
    assert key == "renamed" and state_at_cleanup[key]["pruned_at"]
    assert state_at_cleanup[key]["restore_index_on_unarchive"]


def test_rename_reports_committed_key_when_reindex_is_unavailable(store, monkeypatch):
    from app import routes
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    path, manager = store
    manager.update_item_fields("target", {"vectorize": True})
    monkeypatch.setattr(manager, "_drop_vector_record", lambda *args, **kwargs: None)

    def offline(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(routes, "_get_rag_service", offline)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.memory_manager = manager
    with TestClient(app) as client:
        response = client.post("/memory/target/rename", json={"new_key": "renamed"})
        assert response.status_code == 200
        assert response.json()["retrieval_warning"]
        assert not response.json()["vectorize"]
        assert response.json()["key"] == "renamed"
        assert client.get("/memory/target").status_code == 404
        forget = client.post("/memory/renamed/memorize", json={"value": False})
        assert forget.status_code == 503 and "cleanup" in forget.json()["detail"]
    assert memory_store.load(path)["renamed"]["vectorize"] is False
