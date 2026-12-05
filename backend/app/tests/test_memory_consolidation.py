import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from app.routes_memory_consolidation import router
from app.services.memory_consolidation import MemoryConsolidation, ReviewConflict
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def store(tmp_path):
    return MemoryConsolidation(tmp_path / "memory.sqlite3")


def put(store, key, **record):
    with sqlite3.connect(store.path) as db:
        db.execute(
            """INSERT INTO memories(key,payload) VALUES(?,?)
               ON CONFLICT(key) DO UPDATE SET payload=excluded.payload""",
            (key, json.dumps(record)),
        )


def sources(store):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT key,payload FROM memories ORDER BY key").fetchall()


def test_scan_pages_keep_originals_and_decisions(store):
    put(store, "note-a", value="Keep copper foil dry")
    put(store, "note-b", value="Keep copper foil dry")
    put(store, "project.desk", value="Use bamboo feet")
    put(store, "weekly", value="Confirm the venue", review_at=time.time() - 60)
    put(store, "empty", value={})
    put(
        store,
        "already-tagged",
        value={"text": "This is a project", "tags": ["project"]},
    )
    original = sources(store)
    batch = store.scan_batch(limit=2)
    assert not batch["done"] and batch["scanned"] == 2
    # Resume in a fresh service, as the application does after process loss.
    resumed = MemoryConsolidation(store.path)
    while not batch["done"]:
        batch = resumed.scan_batch(batch["next_cursor"], limit=2)
    assert batch["pending"] == 4
    proposals = resumed.page()["proposals"]
    duplicates = [p for p in proposals if p["kind"] == "duplicate"]
    assert len(duplicates) == 1 and duplicates[0]["source_keys"] == ["note-a", "note-b"]
    assert duplicates[0]["source_previews"][0]["preview"] == "Keep copper foil dry"
    assert store.page("accepted")["total"] == 0
    accepted = store.decide(duplicates[0]["id"], "accept")
    assert store.decide(accepted["id"], "accept") == accepted
    with pytest.raises(ReviewConflict):
        store.decide(accepted["id"], "dismiss")
    assert store.decide(accepted["id"], "reopen")["status"] == "pending"
    with pytest.raises(ReviewConflict):
        store.decide(accepted["id"], "accept", revision=duplicates[0]["revision"])
    store.decide(accepted["id"], "dismiss")
    assert resumed.scan_batch()["created"] == 0
    assert resumed.page("dismissed")["total"] == 1 and sources(store) == original


def test_chat_duplicate_lookup_requires_two_matched_current_unexpired_revisions(store):
    put(store, "a", value="Please use the cedar project meeting room.")
    put(store, "b", value="Please use the cedar project meeting room.")
    put(store, "c", value="Use the cedar project meeting room.")
    store.scan_batch()
    for proposal in store.page()["proposals"]:
        store.decide(proposal["id"], "accept")
    lookup = store.reviewed_duplicate_neighbors
    assert lookup(store.path, ["a", "b", "c"]) == {"a": {"b"}, "b": {"a"}}
    assert lookup(store.path, ["a", "c"]) == {}
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE consolidation_proposals SET expires_at=1 WHERE rule='duplicate'"
        )
    assert lookup(store.path, ["a", "b"]) == {}
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE consolidation_proposals SET expires_at=NULL,revision_b='old' WHERE rule='duplicate'"
        )
    assert lookup(store.path, ["a", "b"]) == {}


def test_ineligible_and_stale_sources_never_surface(store):
    for key, flags in [
        ("bank", {"sensitivity": "protected"}),
        ("token", {"sensitivity": "secret"}),
        ("sealed", {"encrypted": True}),
        ("gone", {"archived": True}),
        ("excluded", {"rag_excluded": True}),
        ("old", {"lifecycle": "prunable", "decay_at": 1}),
        ("legacy", {"end_time": "2021-01-01T00:00:00Z", "evergreen": False}),
        ("generated", {"self_originated": True}),
    ]:
        put(store, key, value="A project named Indigo", **flags)
    put(
        store,
        "embedded",
        value={"text": "Secret project", "privacy": "public", "sensitivity": "secret"},
    )
    put(store, "current", value="Project violet")
    assert store.scan_batch()["eligible"] == 1
    proposal = store.page()["proposals"][0]
    store.decide(proposal["id"], "accept")
    put(store, "current", value="Project violet", last_accessed_at=123)
    assert store.page("accepted")["total"] == 1
    put(store, "current", value="Project violet", sensitivity="secret")
    assert store.page("accepted")["total"] == 0
    hidden = store.page("stale")["proposals"][0]
    assert hidden["source_previews"] == hidden["source_keys"] == []
    with pytest.raises(ReviewConflict):
        store.decide(proposal["id"], "accept")
    assert store.scan_batch()["created"] == 0
    put(store, "current", value="Project green")
    assert store.scan_batch()["created"] == 1
    fresh = store.page()["proposals"][0]
    assert fresh["id"] != proposal["id"]
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM memories WHERE key='current'")
    assert store.pending_count() == 0
    with pytest.raises(ReviewConflict):
        store.decide(fresh["id"], "accept")


def test_parallel_first_open_installs_atomic_schema(tmp_path):
    path = tmp_path / "new.sqlite3"
    barrier = Barrier(2)

    def open_store(_):
        barrier.wait(timeout=10)
        return MemoryConsolidation(path).pending_count()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(open_store, range(2))) == [0, 0]


def test_slight_rewordings_are_reviewable_and_distinct_from_exact_matches(store):
    original = (
        "Please utilize the local archive for 2 completed reviews prior to Friday."
    )
    revised = "Use a local archive for 2 completed reviews before Friday."
    put(store, "a", value=original)
    put(store, "b", value=revised)
    put(store, "c", value=revised)
    put(store, "negated", value=revised.replace("Use", "Don't use"))
    put(store, "quantity", value=revised.replace("2", "3"))
    put(
        store,
        "reordered",
        value="Use completed reviews for 2 local archives before Friday.",
    )
    put(store, "other-source", value=revised.replace("local", "remote"))
    # Signatures can be found across independently committed pages.
    batch = store.scan_batch(limit=2)
    while not batch["done"]:
        batch = store.scan_batch(batch["next_cursor"], limit=2)
    proposals = store.page()["proposals"]
    relationships = [(p["predicate"], p["source_keys"]) for p in proposals]
    assert ("similar_wording", ["a", "b"]) in relationships
    assert ("same_content_as", ["b", "c"]) in relationships
    assert len(proposals) == 2
    similar = next(p for p in proposals if p["kind"] == "similar")
    store.decide(similar["id"], "accept")
    assert store.scan_batch()["created"] == 0
    graph = {
        "nodes": [{"id": key, "type": "memory", "label": key} for key in ("a", "b")],
        "links": [],
        "metadata": {"anchor_count": 0, "explicit_edge_count": 0},
    }
    visible = store.augment_projection(graph)["links"]
    assert [(e["source"], e["target"], e["category"]) for e in visible] == [
        ("a", "b", "similar_wording")
    ]
    put(store, "b", value="Archive the reviews next month.")
    assert store.page("accepted")["total"] == 0
    assert (
        store.scan_batch()["created"] == 1
    )  # remaining pair a and c is now the candidate


def test_caller_transaction_owns_checkpoint_and_candidates(store):
    put(store, "project", value="Update the paint color")
    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        assert store.scan_batch(connection=db)["created"] == 1
        assert store.pending_count(connection=db) == 1
        db.rollback()
    assert store.pending_count() == 0


def test_reviewed_edges_in_existing_projection(store):
    put(store, "project.alpha", value="green")
    put(store, "project.beta", value="green")
    store.scan_batch()
    for entry in store.page()["proposals"]:
        store.decide(entry["id"], "accept")

    def graph():
        return {
            "nodes": [
                {"id": "a", "label": "project.alpha", "type": "memory"},
                {"id": "b", "label": "project.beta", "type": "memory"},
            ],
            "links": [],
            "metadata": {"anchor_count": 0, "explicit_edge_count": 0},
        }

    result = MemoryConsolidation.extend_existing_projection(store.path, graph())
    assert result["metadata"]["reviewed_edge_count"] == 3
    assert {edge["category"] for edge in result["links"]} == {
        "tagged_as",
        "same_content_as",
    }
    put(store, "project.alpha", value="green", rag_excluded=True)
    assert (
        MemoryConsolidation.extend_existing_projection(store.path, graph())["metadata"][
            "reviewed_edge_count"
        ]
        == 1
    )


def test_review_api_is_local_only_and_shows_current_source(store):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.memory_manager = SimpleNamespace(_store_path=store.path)
    client = TestClient(app)
    put(store, "project", value="Open the local workshop")
    store.scan_batch()
    route = "/api/memory-consolidation"
    assert (
        client.get(
            route + "/review", headers={"x-forwarded-for": "203.0.113.7"}
        ).status_code
        == 403
    )
    item = client.get(route + "/review").json()["proposals"][0]
    decision_url = f"{route}/review/{item['id']}"
    assert client.post(decision_url, json={"decision": "accept"}).status_code == 200
    assert client.get(route + "/graph").json()["edges"][0]["tag"] == "project"
    put(store, "project", value="Different text")
    assert client.post(decision_url, json={"decision": "accept"}).status_code == 409
    assert client.get(route + "/graph").json()["total"] == 0


def test_search_approved_tags_and_both_source_keys_before_paging(store):
    put(store, "desk_0", value="Project Redwood")
    put(store, "deskX0", value="Different project")
    put(store, "z-tail", value="Project Redwood")
    store.scan_batch()
    for proposal in store.page()["proposals"]:
        store.decide(proposal["id"], "accept")
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.memory_manager = SimpleNamespace(_store_path=store.path)
    client = TestClient(app)

    def search(q, **params):
        response = client.get(
            "/api/memory-consolidation/graph", params={"q": q, **params}
        )
        response.raise_for_status()
        return response.json()

    first = search("PRO", limit=1)
    second = search("PRO", limit=1, offset=1)
    assert first["total"] == second["total"] == 3
    assert first["edges"][0]["id"] != second["edges"][0]["id"]
    assert first["edges"][0]["tag"] == "project"
    assert search("desk_")["total"] == 2 and search("%")["total"] == 0
    assert {edge["kind"] for edge in search("z-t")["edges"]} == {"tag", "duplicate"}
    put(store, "desk_0", value="Project Redwood", sensitivity="protected")
    assert search("desk_")["total"] == 0
    assert search("z-t")["total"] == 1
