import json
import sqlite3
import time

import pytest
from app.services.graph_memory_recall import graph_hit_is_current, graph_memory_matches
from app.services.memory_consolidation import MemoryConsolidation
from app.tests.test_temporal_memory import save, scan
from app.utils.graph_store import GraphStore, memory_source_revision


def note(store, key, value, **fields):
    save(store, key, value, **{"created_at": 10, "wording_updated_at": 11, **fields})


def attach(graph, name, key, **claim):
    node = graph.upsert_node(
        node_kind="entity", node_type="project", canonical_name=name
    )
    return graph.upsert_claim(
        predicate="sample_carrier",
        roles=[
            {"role_name": "project", "node_id": node["node_id"]},
            {"role_name": "comment", "value": "graph wording is not quoted evidence"},
        ],
        **{"source_kind": "memory", "source_ref": key, **claim},
    )


@pytest.fixture
def project(tmp_path):
    source = MemoryConsolidation(tmp_path / "example.sqlite3")
    return source, GraphStore(source.path)


def search(source, query="Who is the sample carrier for Black Tern?", **kw):
    return graph_memory_matches(source.path, query, **{"workspace_profiles": [], **kw})


def test_natural_recall_finds_the_exact_source_by_graph_alias(project):
    source, graph = project
    note(
        source,
        "opaque:field-A",
        "The amber box goes with Imani.",
        rag_doc_id="vector-9",
    )
    attach(graph, "Black Tern", "opaque:field-A")
    note(source, "other", "The slate box goes with Oliver.")
    attach(graph, "Black Turn", "other")
    attach(
        graph,
        "Black Tern",
        "other",
        source_kind="document",
        metadata={"memory_key": "other"},
    )
    [hit] = search(source)
    assert hit["metadata"] == {
        "source": "memory:opaque:field-A",
        "memory_key": "opaque:field-A",
        "retrieved_via": "graph",
    }
    assert hit["text"] == "The amber box goes with Imani."
    assert hit["id"] == "vector-9" and 0 < hit["score"] <= 1
    assert "graph wording" not in str(hit)
    assert search(source, "Which bus serves the airstrip?") == []
    assert search(source, "What about Black?") == []
    [descriptive] = search(
        source,
        "Which storage cabinet contains the spare inspection kit for Black Tern this winter?",
    )
    assert (
        descriptive["metadata"]["memory_key"] == "opaque:field-A"
        and descriptive["score"] >= 0.45
    )
    assert (
        search(
            source, "Which spare inspection kits does Black Owl share with Copper Tern?"
        )
        == []
    )
    assert {h["metadata"]["memory_key"] for h in search(source, "sample carrier")} == {
        "opaque:field-A",
        "other",
    }


def test_many_claims_for_one_source_do_not_hide_another_eligible_note(project):
    source, graph = project
    note(source, "original", "The older receipt is in drawer two.")
    attach(graph, "Black Tern", "original")
    note(source, "frequent", "The newer receipt is in drawer five.")
    node = graph.upsert_node(
        node_kind="entity", node_type="project", canonical_name="Black Tern"
    )
    for index in range(97):
        graph.upsert_claim(
            claim_id=f"inspection-{index}",
            predicate="inspection",
            roles=[{"role_name": "project", "node_id": node["node_id"]}],
            source_kind="memory",
            source_ref="frequent",
        )
    assert [
        hit["metadata"]["memory_key"] for hit in search(source, "Black Tern", limit=2)
    ] == [
        "frequent",
        "original",
    ]

    note(source, "frequent", "That association was incorrect.", wording_updated_at=18)
    [remaining] = search(source, "Black Tern", limit=2)
    assert remaining["metadata"]["memory_key"] == "original"


def test_score_counts_named_roles_and_returns_only_native_ids(project):
    source, graph = project
    note(source, "correct", "The December crew is approved.")
    note(source, "near", "An unrelated assignment.")
    for key, other in [("correct", "Cedar Office"), ("near", "Canal Office")]:
        roles = [
            {
                "role_name": name,
                "node_id": graph.upsert_node(
                    node_kind="entity", node_type="place", canonical_name=name
                )["node_id"],
            }
            for name in ["Larch Hall", other]
        ]
        graph.upsert_claim(
            predicate="coordinates", roles=roles, source_kind="memory", source_ref=key
        )
    hits = search(source, "Larch Hall and Cedar Office")
    assert [h["metadata"]["memory_key"] for h in hits] == ["correct", "near"]
    assert hits[0]["score"] > hits[1]["score"] and hits[0]["id"] is None


@pytest.mark.parametrize("legacy", [False, True])
def test_link_expires_on_wording_correction_and_reused_key(project, legacy):
    source, graph = project
    note(source, "case", "Amber box.")
    claim = attach(graph, "Black Tern", "case")
    if legacy:
        with sqlite3.connect(source.path) as db:
            db.execute("UPDATE graph_claims SET metadata_json='{}'")
    [original] = search(source)
    now = claim["created_at"] + 2
    note(source, "case", "Corrected to slate.", wording_updated_at=now)
    assert not graph_hit_is_current(
        original,
        {"value": "Corrected to slate.", "created_at": 10, "wording_updated_at": now},
    )
    assert search(source) == []
    with sqlite3.connect(source.path) as db:
        db.execute("DELETE FROM memories WHERE key='case'")
    assert search(source) == []
    note(source, "case", "Amber box.", created_at=now + 1, wording_updated_at=now + 1)
    assert search(source) == []


@pytest.mark.parametrize(
    "metadata",
    [
        {"memory_key": "similar-case"},
        {"memory_source_ref": None},
        {"memory_source_ref": {"key": "similar-case", "revision": "x"}},
    ],
)
def test_ambiguous_or_unbound_link_never_uses_a_sibling(project, metadata):
    source, graph = project
    note(source, "case", "One.")
    note(source, "similar-case", "Two.")
    attach(graph, "Black Tern", "case")
    with sqlite3.connect(source.path) as db:
        db.execute("UPDATE graph_claims SET metadata_json=?", (json.dumps(metadata),))
    assert search(source) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"sensitivity": "protected"},
        {"sensitivity": "secret"},
        {"archived": True},
        {"rag_excluded": True},
        {"self_originated": True},
        {"value": {"privacy": "protected", "text": "private"}},
        {"lifecycle": "prunable", "decay_at": 1},
    ],
)
def test_hidden_sources_are_omitted_even_after_claim_was_written(project, changes):
    source, graph = project
    note(source, "case", "Amber.")
    attach(graph, "Black Tern", "case")
    [hit] = search(source)
    item = {"value": "Amber.", "created_at": 10, "wording_updated_at": 11, **changes}
    save(source, "case", **item)
    assert not graph_hit_is_current(hit, item)
    assert search(source) == []


def test_automatic_index_and_workspace_rules_are_rechecked(project):
    source, graph = project
    note(source, "case", "Amber.", source_sync_namespace="office", vectorize=False)
    attach(graph, "Black Tern", "case")
    [hit] = search(source)
    assert search(source, require_indexed=True) == []
    assert not graph_hit_is_current(
        hit,
        {"value": "Amber.", "created_at": 10, "wording_updated_at": 11},
        require_indexed=True,
    )
    private = [
        {
            "id": "lab",
            "namespace": "office",
            "private_patterns": ["case"],
            "privacy_mode": "open",
        }
    ]
    assert search(source, workspace_profiles=private) == []


def test_temporally_superseded_note_is_excluded_before_loading_its_text(
    project, monkeypatch
):
    source, graph = project
    note(source, "old", "As of May 2025, Ari works at Linden Hall.")
    note(source, "current", "As of August 2025, Ari is on leave from Linden Hall.")
    attach(graph, "Black Tern", "old")
    proposal = next(
        p for p in scan(source) if set(p["source_keys"]) == {"old", "current"}
    )
    source.decide(proposal["id"], "accept", revision=proposal["revision"])

    def deny(*args):
        pytest.fail("Superseded source was read")

    monkeypatch.setattr(MemoryConsolidation, "_source", staticmethod(deny))
    assert search(source) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"valid_to": 1},
        {"valid_from": 4e9},
        {"status": "archived"},
        {"epistemic_status": "superseded"},
        {"epistemic_status": "hypothesized"},
        {"metadata": {"origin": "assistant_proposal"}},
        {"metadata": {"accepted_by_user": False}},
    ],
)
def test_inactive_or_uncertain_claims_do_not_introduce_a_source(project, fields):
    source, graph = project
    note(source, "case", "Amber.")
    attach(graph, "Black Tern", "case", **fields)
    assert search(source) == []


def test_older_link_is_discoverable_beyond_the_result_window(project):
    source, graph = project
    note(source, "case", "Amber.")
    attach(graph, "Black Tern", "case")
    now = time.time()
    count = 15000
    with sqlite3.connect(source.path) as db:
        db.executemany(
            "INSERT INTO graph_nodes VALUES(?, 'entity', 'project', ?, '', '{}','active',?,?)",
            ((f"other-{i}", f"Other project {i}", now, now) for i in range(count)),
        )
        db.executemany(
            "INSERT INTO graph_claims VALUES(?,'relation','governs','active','asserted',1,NULL,NULL,NULL,'memory','case','{}',?,?)",
            ((f"other-{i}", now, now) for i in range(count)),
        )
        db.executemany(
            "INSERT INTO graph_claim_roles VALUES(?,'subject',0,?,NULL,'{}')",
            ((f"other-{i}", f"other-{i}") for i in range(count)),
        )
    assert [hit["metadata"]["memory_key"] for hit in search(source)] == ["case"]


def test_legacy_save_yields_its_plaintext_and_distinct_document_provenance(project):
    source, graph = project
    value = {
        "text": "The instruments go in the amber box.",
        "graph_nodes": [{"summary_text": "Do not send graph summary to chat"}],
        "graph_claims": [{"roles": [{"value": "not a quotation"}]}],
    }
    note(source, "case", value)
    item = {"value": value, "created_at": 10, "wording_updated_at": 11}
    attach(
        graph,
        "Black Tern",
        "journal-88",
        source_kind="document",
        saved_memory_source=("case", memory_source_revision(item)),
    )
    [hit] = search(source)
    assert hit["metadata"]["memory_key"] == "case" and hit["text"] == value["text"]
    assert "graph summary" not in str(hit)


def test_absent_graph_falls_back_without_creating_a_database(tmp_path):
    path = tmp_path / "missing.sqlite3"
    assert graph_memory_matches(path, "Black Tern", workspace_profiles=[]) == []
    assert not path.exists()


@pytest.mark.parametrize("sensitive_part", ["claim", "label", "role"])
def test_hidden_graph_metadata_cannot_introduce_visible_memory(project, sensitive_part):
    source, graph = project
    note(source, "case", "Otherwise visible source.")
    attach(graph, "Black Tern", "case")
    table, field = {
        "claim": ("graph_claims", "metadata_json"),
        "label": ("graph_nodes", "attributes_json"),
        "role": ("graph_claim_roles", "metadata_json"),
    }[sensitive_part]
    with sqlite3.connect(source.path) as db:
        db.execute(
            f"UPDATE {table} SET {field}=json_set({field},'$.sensitivity','secret')"
        )
    assert search(source) == [] and search(source, "sample carrier") == []


def test_legacy_database_without_name_index_remains_read_only(project):
    source, graph = project
    note(source, "receipt", "In the office.")
    attach(graph, "Élan d'Or", "receipt")
    with sqlite3.connect(source.path) as db:
        db.execute("DROP INDEX idx_graph_nodes_recall_name")
    [hit] = search(source, "What did Élan d'Or record?")
    assert hit["metadata"]["memory_key"] == "receipt"
    with sqlite3.connect(source.path) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='idx_graph_nodes_recall_name'"
        ).fetchone()
