import sqlite3

import pytest
from app.base_services import MemoryManager
from app.services.memory_consolidation import MemoryConsolidation
from app.services.reviewed_recall import reviewed_relationship
from app.tests.test_temporal_memory import save, scan, seed_program
from app.tools import memory
from app.utils import generate_signature
from app.utils.privacy_policy import data_policy_scope, policy_for_destination


@pytest.fixture
def project(tmp_path):
    store = MemoryConsolidation(tmp_path / "project.sqlite3")
    for key, value in {
        "autumn-leave": "As of October 2025, Amira is on leave from North Ink to attend Larch MDS.",
        "larch-study": "As of October 2025, Amira enrolled in Larch MDS.",
        "larch-deadline": "The Larch MDS program ends in April 2028.",
        "lark-deadline": "The Lark MDS program ends in October 2027.",
    }.items():
        save(store, key, value)
    proposal = next(
        row for row in scan(store) if "larch-deadline" in row["source_keys"]
    )
    return store, proposal


def test_reviewed_link_follows_current_canonical_source_then_withdraws_on_reopen_and_edit(
    project,
):
    store, proposal = project
    anchors = ["autumn-leave", "larch-study"]

    def lookup():
        return reviewed_relationship(
            store.path, anchors, workspace_profiles=[], require_indexed=True
        )

    assert lookup() is None
    store.decide(proposal["id"], "accept")
    expected = {
        "anchor_ref": {"key": "autumn-leave"},
        "source_ref": {"key": "larch-deadline"},
        "excerpt": "The Larch MDS program ends in April 2028.",
    }
    assert lookup() == expected
    assert (
        reviewed_relationship(
            store.path, [*anchors, "larch-deadline"], workspace_profiles=[]
        )
        is None
    )
    store.decide(proposal["id"], "reopen")
    assert lookup() is None
    store.decide(proposal["id"], "accept")
    save(store, "larch-deadline", "The Larch MDS program ends in May 2028.")
    assert lookup() is None


@pytest.mark.parametrize(
    "fields",
    [
        {"rag_excluded": True},
        {"sensitivity": "protected"},
        {"sensitivity": "secret"},
        {"archived": True},
        {"pruned_at": 1},
        {"source_sync_namespace": "other-room"},
        {"lifecycle": "prunable", "decay_at": 1},
    ],
)
def test_source_visibility_is_checked_again_before_crossing_a_link(project, fields):
    import json

    store, proposal = project
    store.decide(proposal["id"], "accept")
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE memories SET payload=json_patch(payload,?) WHERE key='larch-deadline'",
            (json.dumps(fields),),
        )
    assert (
        reviewed_relationship(store.path, ["autumn-leave"], workspace_profiles=[])
        is None
    )


def test_index_opt_out_and_workspace_hide_the_reviewed_source(project):
    store, proposal = project
    store.decide(proposal["id"], "accept")
    with sqlite3.connect(store.path) as db:
        db.execute(
            """UPDATE memories SET payload=json_set(payload,'$.vectorize',json('false'),'$.rag_doc_id','stale') WHERE key='larch-deadline'"""
        )
    assert (
        reviewed_relationship(
            store.path, ["autumn-leave"], workspace_profiles=[], require_indexed=True
        )
        is None
    )
    # The persisted decision still exists if only retrieval index metadata changed.
    assert reviewed_relationship(store.path, ["autumn-leave"], workspace_profiles=[])[
        "source_ref"
    ] == {"key": "larch-deadline"}
    with sqlite3.connect(store.path) as db:
        db.execute(
            """UPDATE memories SET payload=json_set(payload,'$.source_sync_namespace','room')"""
        )
    profiles = [
        {
            "id": "larch",
            "namespace": "room",
            "private_patterns": ["larch-deadline"],
            "privacy_mode": "open",
        }
    ]
    assert (
        reviewed_relationship(store.path, ["autumn-leave"], workspace_profiles=profiles)
        is None
    )


def test_deleted_source_and_held_wording_cannot_be_followed(project, monkeypatch):
    store, proposal = project
    store.decide(proposal["id"], "accept")
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM memories WHERE key='larch-deadline'")
    assert (
        reviewed_relationship(store.path, ["autumn-leave"], workspace_profiles=[])
        is None
    )
    save(store, "before", "As of May 2025, Dev works at Pine Mill.")
    save(store, "after", "As of August 2025, Dev is on leave from Pine Mill.")
    transition = next(
        p for p in scan(store) if set(p["source_keys"]) == {"before", "after"}
    )
    store.decide(transition["id"], "accept")

    def deny(*args):
        pytest.fail(
            "A superseded relationship should be rejected before reading wording"
        )

    monkeypatch.setattr(MemoryConsolidation, "_source", staticmethod(deny))
    assert reviewed_relationship(store.path, ["after"], workspace_profiles=[]) is None


def call_tool(key, **options):
    args = {"key": key, **options}
    return memory.recall(
        **args, user="owner", signature=generate_signature("owner", "recall", args)
    )


@pytest.mark.parametrize("first", ["program", "employment"])
def test_current_leave_reaches_program_end_without_opening_superseded_employment(
    tmp_path, monkeypatch, first
):
    store = MemoryConsolidation(tmp_path / "employment.sqlite3")
    seed_program(store)
    proposals = scan(store)
    change = next(p for p in proposals if "work" in p["source_keys"])
    program = next(p for p in proposals if "end" in p["source_keys"])
    assert set(change["source_keys"]) == {"work", "leave"}
    assert set(program["source_keys"]) == {"study", "end", "leave", "primary"}
    decisions = (program, change) if first == "program" else (change, program)
    store.decide(decisions[0]["id"], "accept")
    assert reviewed_relationship(store.path, ["leave"], workspace_profiles=[]) is None
    store.decide(decisions[1]["id"], "accept")

    load_source = MemoryConsolidation._source
    opened = []

    def record_source(db, key, now):
        opened.append(key)
        return load_source(db, key, now)

    monkeypatch.setattr(MemoryConsolidation, "_source", staticmethod(record_source))
    expected = {
        "anchor_ref": {"key": "leave"},
        "source_ref": {"key": "end"},
        "excerpt": "The Cedar MDS program ends in July 2027.",
    }
    assert (
        reviewed_relationship(
            store.path, ["leave"], workspace_profiles=[], require_indexed=True
        )
        == expected
    )
    manager = MemoryManager({"memory_store_path": str(store.path)})
    monkeypatch.setattr(memory, "_MANAGER", manager)
    with data_policy_scope(
        policy_for_destination("local", None)
    ), memory.owner_reviewed_recall():
        result = call_tool("leave", include_source_ref=True)
        assert result["source_ref"] == {"key": "leave"}
        assert result["supporting_source"] == expected
    assert "work" not in opened and "end" in opened


def test_recall_exposes_one_supporting_source_only_under_host_local_authority(
    project, monkeypatch
):
    store, proposal = project
    store.decide(proposal["id"], "accept")
    manager = MemoryManager({"memory_store_path": str(store.path)})
    monkeypatch.setattr(memory, "_MANAGER", manager)

    def recall(**options):
        return call_tool("autumn-leave", include_source_ref=True, **options)

    with data_policy_scope(policy_for_destination("local", None)):
        assert "supporting_source" not in recall()
        with memory.owner_reviewed_recall():
            result = recall()
            assert result["source_ref"] == {"key": "autumn-leave"}
            assert result["supporting_source"]["source_ref"] == {
                "key": "larch-deadline"
            }
            assert "supporting_source" not in recall(for_external=True)
    with data_policy_scope(
        policy_for_destination("api", None)
    ), memory.owner_reviewed_recall():
        assert "supporting_source" not in recall()


@pytest.mark.parametrize("suffixes", [("2023", "2024"), ("2024", "2023")])
def test_ambiguous_long_keys_offer_both_refs_in_any_insertion_order(
    tmp_path, monkeypatch, suffixes
):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "mem.sqlite3")})
    monkeypatch.setattr(memory, "_MANAGER", manager)
    for suffix in suffixes:
        manager.upsert_item("beacon-guide-" + suffix, "The " + suffix + " edition")
    for query in ("beacon-guide-202", "beacon-guide-2028"):
        result = call_tool(query, mode="memory", include_source_ref=True)
        assert result["error"] == "not_found" and "value" not in result
        assert {row["source_ref"]["key"] for row in result["suggestions_detail"]} == {
            "beacon-guide-2023",
            "beacon-guide-2024",
        }


@pytest.mark.parametrize("field", ["source", "root_source"])
def test_legacy_knowledge_hits_keep_the_canonical_ref_when_rehydrated(
    tmp_path, monkeypatch, field
):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "mem.sqlite3")})
    manager.upsert_item("larch-deadline", "The April 2028 deadline.")
    manager.update_item_fields("larch-deadline", {"vectorize": True})
    monkeypatch.setattr(memory, "_MANAGER", manager)

    class Index:
        def query(self, *args, **kwargs):
            return [
                {
                    "id": "vector-doc",
                    "text": "discarded stale wording",
                    "metadata": {field: "memory:larch-deadline#chunk:1"},
                    "score": 0.95,
                }
            ]

    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: Index())
    result = call_tool("April", mode="vector", include_source_ref=True)
    [hit] = result["matches"]
    assert hit["key"] == hit["source_ref"]["key"] == "larch-deadline"
    assert hit["id"] == "vector-doc" and "April 2028" in hit["snippet"]


def test_model_distinguishes_a_failed_backend_from_a_successful_empty_query(
    tmp_path, monkeypatch
):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "mem.sqlite3")})
    monkeypatch.setattr(memory, "_MANAGER", manager)

    class Index:
        def query(self, *args, **kwargs):
            raise RuntimeError("private fixture detail")

    index = Index()
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: index)

    def search():
        return call_tool("missing term", mode="vector", include_source_ref=True)

    result = search()
    assert result["error"] == "retrieval_unavailable" and result[
        "unavailable_sources"
    ] == ["vector"]
    assert "private fixture detail" not in str(result)
    monkeypatch.setattr(index, "query", lambda *args, **kwargs: [])
    assert search()["error"] == "not_found"
