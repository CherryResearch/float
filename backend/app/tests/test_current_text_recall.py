"""Default chat and signed recall use independent, source-bound text evidence."""

import pytest
from app import tools
from app.services.current_text_recall import (
    collect_text_candidates,
    group_source_candidates,
)
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.tests.test_graph_linked_recall_tool import invoke
from app.tools import memory


def test_independent_lanes_group_chunks_and_survive_an_adapter_failure():
    lexical = {
        "id": "chunk-1",
        "text": "Frost kiln",
        "score": 0.9,
        "metadata": {"knowledge_id": "doc-a"},
    }
    vector = {
        "id": "mirror-4",
        "text": "old passage",
        "score": 0.3,
        "metadata": {"knowledge_id": "doc-a"},
    }
    other = {
        "id": "some-memory",
        "text": "notes",
        "score": 0.6,
        "metadata": {"memory_key": "doc-a"},
    }

    class Index:
        def search_text_candidates(self, query, top_k):
            return [lexical]

        def query(self, query, top_k):
            return [other, vector]

    index = Index()
    hits, missing = collect_text_candidates(index, "Frost kiln", 5)
    assert not missing
    assert group_source_candidates("Frost kiln", hits, [])[0]["metadata"][
        "retrieval_methods"
    ] == ["canonical", "vector"]
    assert [h["id"] for h in group_source_candidates("Frost kiln", hits, [])] == [
        "chunk-1",
        "some-memory",
    ]

    def broken(query, top_k):
        raise RuntimeError("synthetic index outage")

    index.query = broken
    hits, missing = collect_text_candidates(index, "Frost kiln", 5)
    assert missing == ["vector"] and [h["id"] for h in hits] == ["chunk-1"]
    index.search_text_candidates = broken
    assert collect_text_candidates(index, "Frost kiln", 5) == (
        [],
        ["canonical", "vector"],
    )


def test_automatic_and_tool_text_search_with_an_empty_vector_shortlist(
    monkeypatch, tmp_path
):
    client, manager, service, prompts = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: service)
    public_id = service.ingest_text(
        "The Beryl winch needs a triangular wrench.",
        {"source": "workshop-manual", "title": "Beryl winch"},
    )
    service.ingest_text(
        "The Beryl winch owner wrote a private postcard.",
        {"source": "personal-card"},
        mirror_vector=False,
    )
    service.ingest_text(
        "The Beryl winch is on an excluded receipt.",
        {"source": "filed-away", "rag_excluded": True},
    )
    monkeypatch.setattr(service.backend, "query", lambda *args, **kwargs: [])
    question = "Beryl winch"
    result = client.post(
        "/api/chat",
        json={
            "mode": "local",
            "message": question,
            "message_id": "m",
            "session_id": "text",
            "use_vision_rag": False,
        },
    )
    result.raise_for_status()
    [hit] = result.json()["metadata"]["rag"]["matches"]
    assert hit["source_ref"] == {"knowledge_id": public_id}
    assert hit["metadata"]["retrieved_via"] == "lexical"
    assert "triangular wrench" in str(prompts["text"])
    assert "private postcard" not in str(prompts["text"])
    assert "excluded receipt" not in str(prompts["text"])

    explicit = invoke(manager, "recall", {"key": question, "include_source_ref": True})
    assert any(row["source_ref"] == hit["source_ref"] for row in explicit["matches"])
    assert "excluded receipt" not in str(explicit)


def test_old_knowledge_rows_require_a_matching_local_mirror(monkeypatch, tmp_path):
    _, _, service, _ = build_recall_runtime(monkeypatch, tmp_path)
    legacy = service.canonical_store.upsert_document(
        source="archival-register",
        text="The cobalt bell rings twice.",
        metadata={},
        chunk_texts=["The cobalt bell rings twice."],
    )
    metadata = legacy["chunks"][0]["metadata"]
    assert "recall_indexed" not in metadata
    assert not service.text_candidate_was_indexed(metadata)
    assert service.rehydrate_canonical_document(
        legacy["text"], legacy["metadata"], knowledge_id=legacy["id"]
    )
    assert service.text_candidate_was_indexed(metadata)
    assert not service.text_candidate_was_indexed(
        {**metadata, "knowledge_id": "another"}
    )
    assert not service.text_candidate_was_indexed({**metadata, "recall_indexed": False})
    monkeypatch.setattr(service, "_remote_retrieval", lambda: True)
    assert not service.text_candidate_was_indexed(metadata)


def test_exact_document_read_never_falls_back_to_a_memory_or_deleted_document(
    monkeypatch, tmp_path
):
    _, manager, service, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: service)
    doc_id = service.ingest_text(
        "Triangle wrench, edition two.", {"source": "workshop"}
    )
    ref = {"knowledge_id": doc_id}
    manager.upsert_item(doc_id, "This is the memory with the same ID.")
    for args in ({"source_ref": ref}, {"query": "knowledge_id:" + doc_id}):
        actual = invoke(manager, "recall", args)
        assert actual["value"] == "Triangle wrench, edition two."
        assert actual["version"] == 1 and actual["source_ref"] == ref
    assert (
        "the memory"
        in invoke(manager, "recall", {"source_ref": {"key": doc_id}})["value"]
    )
    service.canonical_store.delete_identifier(doc_id)
    assert invoke(manager, "recall", {"source_ref": ref}) == {
        "error": "not_found",
        "source_ref": ref,
    }


def test_document_reference_rechecks_current_access_and_refuses_memory_projections(
    monkeypatch, tmp_path
):
    from app.utils.privacy_policy import data_policy_scope, policy_for_destination

    _, manager, service, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: service)
    refs = []
    for meta in (
        {"source": "excluded", "rag_excluded": True},
        {"source": "memory:former", "kind": "memory"},
        {"source": "private-file", "sensitivity": "protected"},
    ):
        refs.append(
            {"knowledge_id": service.ingest_text("Restore the cyan latch.", meta)}
        )
    with data_policy_scope(policy_for_destination("api")):
        for ref in refs:
            assert (
                invoke(manager, "recall", {"source_ref": ref, "allow_protected": True})[
                    "error"
                ]
                == "not_found"
            )


@pytest.mark.parametrize(
    "args",
    [
        {"source_ref": {"knowledge_id": ""}},
        {"knowledge_id": "unqualified"},
        {"source_ref": {"knowledge_id": "a", "key": "a"}},
        {"query": "knowledge_id:", "source_ref": {"knowledge_id": "b"}},
        {"source_ref": {"knowledge_id": "a"}, "query": "another"},
        {"query": "knowledge_id:a", "mode": "vector"},
    ],
)
def test_invalid_document_reference_never_broadens(args):
    from app.utils.tool_args import normalize_and_sanitize_tool_args

    with pytest.raises(ValueError):
        normalize_and_sanitize_tool_args("recall", args)


@pytest.mark.parametrize("name", ["recall", "search_memory_history"])
def test_factory_and_deliberate_approval_preferences_for_recall(name):
    from app.tool_policies import approval_allows_auto_for_tool

    factory = {"approval_level": "all", "_approval_level_explicit": False}
    assert approval_allows_auto_for_tool("all", name, factory)
    assert not approval_allows_auto_for_tool("all", name, {"approval_level": "all"})
    assert not approval_allows_auto_for_tool(
        "all", name, {**factory, "recall_requires_approval": True}
    )
    assert approval_allows_auto_for_tool("high", name, {"approval_level": "high"})
