"""Current memory evidence from graph aliases through Float's signed recall tool."""

import json
from contextlib import nullcontext

import pytest
from app import tools
from app.base_services import MemoryManager
from app.tools import memory
from app.utils import generate_signature
from app.utils.privacy_policy import data_policy_scope, policy_for_destination
from app.utils.tool_args import normalize_and_sanitize_tool_args


def invoke(manager, name, args):
    _, sanitized = normalize_and_sanitize_tool_args(name, args)
    return manager.invoke_tool(
        name,
        user="owner",
        signature=generate_signature("owner", name, sanitized),
        **sanitized,
    )


class EmptyIndex:
    def search_canonical(self, query, top_k):
        return []

    def query(self, query, top_k):
        return []


@pytest.fixture
def graph_note(tmp_path, monkeypatch):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "memory.sqlite3")})
    tools.register_builtin_tools(manager)
    monkeypatch.setattr(memory, "_MANAGER", manager)
    monkeypatch.setattr(memory, "_vectorize_memory_entry", lambda *args, **kwargs: None)
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: EmptyIndex())
    result = invoke(
        manager,
        "remember",
        {
            "key": "slip-82",
            "value": "The inspection kit is inside the amber locker.",
            "graph_nodes": [{"ref": "site", "canonical_name": "Lumen Fjord"}],
            "graph_claims": [
                {
                    "predicate": "inspection_site",
                    "roles": [{"role": "place", "node_ref": "site"}],
                }
            ],
        },
    )
    assert "1 nodes/1 claims" in result
    manager.upsert_item("slip-91", "Unrelated recent shopping note.")
    return manager


def test_signed_hybrid_search_and_followup_return_one_canonical_source(graph_note):
    with data_policy_scope(
        policy_for_destination("local")
    ), memory.owner_reviewed_recall():
        result = invoke(
            graph_note, "recall", {"key": "What is at Lumen Fjord?", "top_k": 1}
        )
        [hit] = result["matches"]
        assert hit["source_ref"] == {"key": "slip-82"}
        assert hit["match"] == "graph" and hit["id"] is None
        assert hit["snippet"] == "The inspection kit is inside the amber locker."
        assert "_memory_source_revision" not in str(result)
        assert "Unrelated recent shopping note" not in str(result)
        opened = invoke(graph_note, "recall", {"source_ref": hit["source_ref"]})
        assert (
            opened["value"] == hit["snippet"]
            and opened["source_ref"] == hit["source_ref"]
        )


@pytest.mark.parametrize("origin,destination", [(False, "local"), (True, "api")])
def test_graph_search_requires_owner_and_local_destination(
    graph_note, monkeypatch, origin, destination
):
    def forbidden(*args, **kwargs):
        pytest.fail("Ordinary recall crossed an unverified owner's graph")

    monkeypatch.setattr(memory, "graph_memory_matches", forbidden)
    owner = memory.owner_reviewed_recall() if origin else nullcontext()
    with data_policy_scope(policy_for_destination(destination)), owner:
        result = invoke(graph_note, "recall", {"key": "Lumen Fjord"})
        assert not result.get("matches")


def test_graph_hit_corrected_during_ordinary_search_is_removed(graph_note, monkeypatch):
    class CorrectingIndex(EmptyIndex):
        def query(self, query, top_k):
            graph_note.upsert_item("slip-82", "The site association was incorrect.")
            return []

    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: CorrectingIndex())
    with data_policy_scope(
        policy_for_destination("local")
    ), memory.owner_reviewed_recall():
        result = invoke(
            graph_note, "recall", {"key": "Lumen Fjord", "include_source_ref": True}
        )
    assert not result.get("matches")
    assert "amber locker" not in str(result)
    assert "site association was incorrect" not in str(result)


def test_graph_and_index_share_a_single_source_and_respect_result_limit(
    graph_note, monkeypatch
):
    graph_note.update_item_fields(
        "slip-82", {"vectorize": True, "rag_doc_id": "doc-82"}
    )

    class OverlappingIndex(EmptyIndex):
        def query(self, query, top_k):
            return [
                {
                    "id": "doc-82",
                    "score": 0.87,
                    "text": "Outdated index excerpt",
                    "metadata": {"source": "memory:slip-82#chunk:1"},
                },
                {"id": "ledger.pdf", "text": "Unrelated", "score": 0.03},
            ]

    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: OverlappingIndex())
    with data_policy_scope(
        policy_for_destination("local")
    ), memory.owner_reviewed_recall():
        result = invoke(graph_note, "recall", {"key": "Lumen Fjord", "top_k": 1})
    [hit] = result["matches"]
    assert hit["id"] == "doc-82" and hit["source_ref"] == {"key": "slip-82"}
    assert "amber locker" in hit["snippet"] and "Outdated" not in str(result)


def test_source_link_works_during_index_outage(graph_note, monkeypatch):
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: None)
    with data_policy_scope(
        policy_for_destination("local")
    ), memory.owner_reviewed_recall():
        result = invoke(
            graph_note, "recall", {"key": "Lumen Fjord", "include_source_ref": True}
        )
    assert result["lookup_status"] == "partial" and result["unavailable_sources"] == [
        "knowledge"
    ]
    assert [hit["source_ref"] for hit in result["matches"]] == [{"key": "slip-82"}]


def test_legacy_index_cannot_use_a_held_graph_claim_as_plaintext(tmp_path, monkeypatch):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "memory.sqlite3")})
    tools.register_builtin_tools(manager)
    monkeypatch.setattr(memory, "_MANAGER", manager)
    sent_to_index = []

    def ingest(text, metadata, **kwargs):
        sent_to_index.append(text)
        return None

    monkeypatch.setattr(memory, "try_ingest_text", ingest)
    result = invoke(
        manager,
        "memory.save",
        {
            "key": "slip-49",
            "text": "Pack the compass in the red pouch.",
            "graph_nodes": [{"ref": "site", "canonical_name": "Cinnabar Inlet"}],
            "graph_claims": [
                {
                    "predicate": "inspection_site",
                    "epistemic_status": "hypothesized",
                    "roles": [{"role": "site", "node_ref": "site"}],
                }
            ],
        },
    )
    key = result["key"]
    stored = manager.get_item(key, touch=False)["value"]
    assert stored["graph_nodes"][0]["canonical_name"] == "Cinnabar Inlet"
    assert sent_to_index == [f"key: {key}\n" + stored["text"]]

    class OldIndex(EmptyIndex):
        def query(self, query, top_k):
            return [
                {
                    "id": "old-chunk",
                    "score": 0.99,
                    "text": json.dumps(stored),
                    "metadata": {"source": f"memory:{key}#chunk:1"},
                }
            ]

    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: OldIndex())
    with data_policy_scope(
        policy_for_destination("local")
    ), memory.owner_reviewed_recall():
        missing = invoke(
            manager,
            "recall",
            {"key": "Cinnabar Inlet", "mode": "vector", "include_source_ref": True},
        )
        assert missing["error"] == "not_found" and not missing.get("matches")
        hybrid = invoke(
            manager, "recall", {"key": "Cinnabar Inlet", "include_source_ref": True}
        )
        assert hybrid["error"] == "not_found" and key not in str(hybrid)
        result = invoke(manager, "recall", {"key": "compass", "mode": "vector"})
        [hit] = result["matches"]
        assert hit["source_ref"] == {"key": key} and hit["snippet"] == stored["text"]
        assert "Cinnabar Inlet" not in str(result)
        fuzzy = invoke(manager, "recall", {"key": "slip-4"})
        assert fuzzy["match"] == "fuzzy" and fuzzy["value"] == stored["text"]
        assert (
            invoke(manager, "recall", {"key": key, "mode": "exact"})["value"] == stored
        )
