"""Directed traversal from current local memory evidence to its visible claims."""

import json
import sqlite3
from contextlib import nullcontext

import pytest
from app.services import graph_memory_recall
from app.services.memory_consolidation import MemoryConsolidation
from app.tests.test_graph_memory_recall import attach, note
from app.tests.test_temporal_memory import scan
from app.tools import graph, memory
from app.utils import generate_signature
from app.utils.graph_store import (
    BOUND_MEMORY_KEY_SQL,
    GraphStore,
    memory_source_revision,
)
from app.utils.privacy_policy import data_policy_scope, policy_for_destination


@pytest.fixture
def records(tmp_path, monkeypatch):
    source = MemoryConsolidation(tmp_path / "evidence.sqlite3")
    store = GraphStore(source.path)
    monkeypatch.setattr(graph, "_GRAPH_STORE", store)
    monkeypatch.setattr(graph_memory_recall, "load_workspace_state", lambda: ([], None))
    return source, store


def lookup(key, **filters):
    args = {"memory_key": key, **filters}
    with memory.owner_reviewed_recall(), data_policy_scope(
        policy_for_destination("local")
    ):
        return graph.query_graph(
            user="test",
            signature=generate_signature("test", "graph.query", args),
            **args,
        )


def empty(result):
    assert result["claims"] == result["nodes"] == []
    assert (
        result["metadata"]["matched_claim_count"]
        == result["metadata"]["excluded_unknown_time_count"]
        == 0
    )
    assert result["metadata"]["truncated"] is False


def test_exact_backlinks_filter_before_limit_counts_and_role_lookup(records):
    source, store = records
    note(source, "field", "The osprey sample is in the field.")
    note(source, "field-other", "Another observation.")
    attach(store, "Unrelated", "field-other", claim_id="a-sibling")
    attach(
        store,
        "Hidden",
        "field",
        claim_id="a-private",
        metadata={"accepted_by_user": False},
    )
    attach(
        store,
        "Hypothesis",
        "field",
        claim_id="a-guess",
        epistemic_status="hypothesized",
    )
    first = attach(store, "Osprey", "field", claim_id="b-valid")
    with store._connect() as db:
        rev = memory_source_revision(source._source(db, "field", 100))
    attach(
        store,
        "Heron",
        "field",
        claim_id="c-file",
        source_kind="file",
        source_ref="field.csv",
        saved_memory_source=("field", rev),
    )
    result = lookup("field", limit=1)
    assert [row["claim_id"] for row in result["claims"]] == ["b-valid"]
    assert [row["canonical_name"] for row in result["nodes"]] == ["Osprey"]
    assert result["metadata"]["matched_claim_count"] == 2
    assert result["metadata"]["truncated"] is True
    [first_again] = lookup(
        "field", role_nodes={"project": first["roles"][0]["node_id"]}
    )["claims"]
    assert first_again == first
    assert [row["source_kind"] for row in lookup("field")["claims"]] == [
        "memory",
        "file",
    ]
    empty(lookup("Field"))
    empty(lookup("field-o"))
    empty(lookup("field", predicate="unknown"))
    result = lookup("field", occurred_from=1)
    assert (
        result["claims"] == []
        and result["metadata"]["excluded_unknown_time_count"] == 2
    )


@pytest.mark.parametrize(
    "change",
    ["corrected", "reused", "forgotten", "archived", "rag_excluded", "protected"],
)
def test_prior_claims_cannot_rebind_through_old_wording_or_reused_keys(records, change):
    source, store = records
    note(source, "field", "Initial note.")
    attach(store, "Osprey", "field", claim_id="prior")
    assert len(lookup("field")["claims"]) == 1
    if change in {"reused", "forgotten"}:
        with sqlite3.connect(store.path) as db:
            db.execute("DELETE FROM memories WHERE key='field'")
        if change == "reused":
            note(source, "field", "Initial note.", created_at=20, wording_updated_at=21)
    elif change == "corrected":
        note(source, "field", "Corrected note.")
    elif change == "protected":
        note(source, "field", "Initial note.", sensitivity="protected")
    else:
        note(source, "field", "Initial note.", **{change: True})
    empty(lookup("field"))


def test_held_or_superseded_source_is_not_opened(records, monkeypatch):
    source, store = records
    note(source, "old", "As of May 2025, Ari works at Linden Hall.")
    note(source, "new", "As of August 2025, Ari is on leave from Linden Hall.")
    attach(store, "Linden", "old", claim_id="before")
    attach(store, "Linden", "new", claim_id="after")
    proposal = next(p for p in scan(source) if set(p["source_keys"]) == {"old", "new"})
    empty(lookup("new"))
    source.decide(proposal["id"], "accept", revision=proposal["revision"])
    assert [c["claim_id"] for c in lookup("new")["claims"]] == ["after"]
    monkeypatch.setattr(
        MemoryConsolidation, "_source", lambda *_: pytest.fail("Read a superseded note")
    )
    empty(lookup("old"))


@pytest.mark.parametrize(
    "part",
    [
        "claim",
        "role",
        "node",
        "literal",
        "source-workspace",
        "file-workspace",
        "node-workspace",
    ],
)
def test_source_and_all_returned_graph_parts_must_be_visible(
    records, monkeypatch, part
):
    source, store = records
    note(source, "field", "An observation.", source_sync_namespace="lab")
    with store._connect() as db:
        rev = memory_source_revision(source._source(db, "field", 100))
    attach(
        store,
        "Osprey",
        "field",
        source_kind="file",
        source_ref="lab.csv",
        saved_memory_source=("field", rev),
    )
    if part.endswith("-workspace"):
        if part == "node-workspace":
            with sqlite3.connect(store.path) as db:
                db.execute(
                    "UPDATE graph_nodes SET canonical_name='private-label.csv', attributes_json=?",
                    (json.dumps({"namespace": "lab"}),),
                )
        hidden = {
            "source-workspace": "field",
            "file-workspace": "lab.csv",
            "node-workspace": "private-label.csv",
        }
        profiles = [
            {
                "namespace": "lab",
                "id": "lab",
                "privacy_mode": "open",
                "private_patterns": [hidden[part]],
            }
        ]
        monkeypatch.setattr(
            graph_memory_recall, "load_workspace_state", lambda: (profiles, None)
        )
    else:
        table, column = {
            "claim": ("graph_claims", "metadata_json"),
            "role": ("graph_claim_roles", "metadata_json"),
            "node": ("graph_nodes", "attributes_json"),
            "literal": ("graph_claim_roles", "value_json"),
        }[part]
        with sqlite3.connect(store.path) as db:
            if part == "literal":
                db.execute(
                    "UPDATE graph_claim_roles SET value_json=? WHERE value_json IS NOT NULL",
                    (json.dumps([{"privacy": "secret", "text": "restricted"}]),),
                )
            else:
                db.execute(
                    f"UPDATE {table} SET {column}=json_set({column}, '$.sensitivity', 'protected')"
                )
    empty(lookup("field"))
    empty(store.query_claims(memory_key="field"))


def test_reverse_lookup_requires_runtime_binding_and_uses_an_index(records):
    source, store = records
    note(source, "field", "An observation.")
    attach(store, "Osprey", "field")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE graph_claims SET metadata_json='{}'")
        plan = db.execute(
            f"EXPLAIN QUERY PLAN SELECT claim_id FROM graph_claims WHERE ({BOUND_MEMORY_KEY_SQL})=?",
            ("field",),
        ).fetchall()
        assert any("idx_graph_claims_memory_key" in str(row) for row in plan)
    empty(lookup("field"))
    assert len(store.query_claims(predicate="sample_carrier")["claims"]) == 1


@pytest.mark.parametrize("owner,where", [(False, "local"), (True, "api"), (True, None)])
def test_untrusted_source_walk_fails_before_opening_graph(monkeypatch, owner, where):
    monkeypatch.setattr(
        graph, "_store", lambda: pytest.fail("Read store without local owner")
    )
    owner_context = memory.owner_reviewed_recall() if owner else nullcontext()
    scope = data_policy_scope(policy_for_destination(where)) if where else nullcontext()
    args = {"memory_key": "field"}
    with owner_context, scope, pytest.raises(PermissionError):
        graph.query_graph(
            user="test",
            signature=generate_signature("test", "graph.query", args),
            **args,
        )


@pytest.mark.parametrize(
    "filters",
    [
        {"memory_key": None},
        {"memory_key": ""},
        {"memory_key": 6},
        {"memory_key": "a" * 513},
        {"memory_key": "field", "mode": "audit"},
    ],
)
def test_invalid_key_cannot_broaden_into_an_ordinary_graph_query(records, filters):
    _, store = records
    with pytest.raises(ValueError, match="memory_key"):
        store.query_claims(**filters)
