"""The local text adapter keeps a single current passage per document."""

import sqlite3

from app.utils.knowledge_store import KnowledgeStore


def test_old_passages_backfill_and_keep_current_across_edits_and_delete(tmp_path):
    path = tmp_path / "knowledge.db"
    store = KnowledgeStore(path)
    original = store.upsert_document(
        source="manual",
        text="Workshop instructions",
        metadata={"title": "Glider workshop", "recall_indexed": True},
        chunk_texts=["Tape the frame.", "Place the rudder in the copper cradle."],
    )
    reopened = KnowledgeStore(path)
    (hit,) = reopened.search_passages("copper cradle", 5)
    assert hit["text"] == "Place the rudder in the copper cradle."
    assert hit["metadata"]["knowledge_id"] == original["id"]
    assert hit["metadata"]["chunk_index"] == 1 and hit["metadata"]["recall_indexed"]
    assert (
        reopened.search_passages("glider", 5)[0]["metadata"]["knowledge_id"]
        == original["id"]
    )
    store.upsert_document(
        source="manual",
        text="Secure the sail.",
        metadata={"title": "Wing design"},
        chunk_texts=["Secure the sail."],
    )
    assert reopened.search_passages("copper cradle", 5) == []
    assert reopened.search_passages("glider", 5) == []
    assert reopened.search_passages("sail", 1)[0]["text"] == "Secure the sail."
    assert store.delete_source("manual") and reopened.search_passages("sail", 5) == []


def test_passage_limit_applies_to_distinct_documents_and_queries_are_literal(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    for source, passages in [
        ("long", ["valve fitting", "valve cap", "valve housing"]),
        ("short", ["valve replacement"]),
    ]:
        store.upsert_document(
            source=source, text=" ".join(passages), metadata={}, chunk_texts=passages
        )
    hits = store.search_passages('valve " OR )', 2)
    assert {hit["metadata"]["root_source"] for hit in hits} == {"long", "short"}
    assert len(hits) == 2
    assert store.search_passages("!!!!", 1) == []


def test_text_index_rebuild_and_triggers_are_transactional(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.upsert_document(
        source="jig", text="alder board", metadata={}, chunk_texts=["alder board"]
    )
    assert store.search_passages("alder", 2)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE knowledge_chunks SET text = 'walnut board'")
        db.rollback()
    assert store.search_passages("alder", 2)
    assert store.search_passages("walnut", 2) == []


def test_opted_out_passages_leave_the_local_index(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    for flag in ("rag_excluded", "excluded", "recall_indexed"):
        content = "quartz fastener"
        store.upsert_document(
            source=flag, text=content, metadata={}, chunk_texts=[content]
        )
        assert store.search_passages("quartz", 2)
        store.upsert_document(
            source=flag,
            text=content,
            metadata={flag: flag != "recall_indexed"},
            chunk_texts=[content],
        )
        assert store.search_passages("quartz", 2) == []
        assert store.get_item_by_source(flag)["text"] == content


def test_store_moves_between_sqlite_builds_with_and_without_fts5(monkeypatch, tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.upsert_document(
        source="paper", text="alder", metadata={}, chunk_texts=["alder"]
    )
    assert store.search_passages("alder", 1)
    with monkeypatch.context() as patch:
        patch.setattr(KnowledgeStore, "_has_fts5", staticmethod(lambda conn: False))
        portable = KnowledgeStore(store.path)
        portable.upsert_document(
            source="paper", text="walnut", metadata={}, chunk_texts=["walnut"]
        )
        assert portable.search_passages("walnut", 1)[0]["text"] == "walnut"
    restored = KnowledgeStore(store.path)
    assert restored.search_passages("alder", 1) == []
    assert restored.search_passages("walnut", 1)[0]["text"] == "walnut"
