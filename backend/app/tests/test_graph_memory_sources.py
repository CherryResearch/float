"""A graph claim can identify the exact canonical note that supplied its evidence."""

import pytest
from app.base_services import MemoryManager
from app.tools import memory
from app.utils import generate_signature
from app.utils.graph_store import memory_source_revision


@pytest.fixture
def local_memory(tmp_path, monkeypatch):
    manager = MemoryManager({"memory_store_path": str(tmp_path / "memory.sqlite3")})
    monkeypatch.setattr(memory, "_MANAGER", manager)
    monkeypatch.setattr(memory, "get_rag_service", lambda **kwargs: None)
    return manager


def claim(**provenance):
    return {
        "predicate": "uses",
        "roles": [{"role_name": "equipment", "value": "meter"}],
        **provenance,
    }


@pytest.mark.parametrize("writer", ["remember", "memory.save"])
def test_memory_writers_bind_the_persisted_key_and_preserve_external_provenance(
    local_memory, writer
):
    args = {
        "graph_claims": [
            claim(
                claim_id="meter-source",
                source_kind="file",
                source_ref="equipment.csv",
                metadata={"memory_key": "other-note", "memory_source_ref": "forged"},
            )
        ],
        "vectorize": False,
    }
    if writer == "remember":
        args.update(key="field-note", value="The meter is in the satchel.")
        memory.remember(
            user="test", signature=generate_signature("test", writer, args), **args
        )
        key = args["key"]
    else:
        args["text"] = "The meter is in the satchel."
        key = memory.legacy_memory_save(
            user="test", signature=generate_signature("test", writer, args), **args
        )["key"]
    stored = local_memory._graph_store.get_claim("meter-source")
    assert (stored["source_kind"], stored["source_ref"]) == ("file", "equipment.csv")
    assert stored["metadata"] == {
        "memory_key": key,
        "memory_source_ref": {
            "key": key,
            "revision": memory_source_revision(local_memory.get_item(key, touch=False)),
        },
    }
    assert len(stored["metadata"]["memory_source_ref"]["revision"]) == 64


def test_standalone_typed_reference_binds_once_and_never_retargets(
    local_memory, monkeypatch
):
    graph = local_memory._graph_store
    typed_claim = claim(source_kind="memory", source_ref="sample")
    missing = graph.upsert_claim(**typed_claim)
    assert missing["metadata"]["memory_source_ref"] is None
    local_memory.upsert_item("sample", {"count": False})
    assert graph.get_claim(missing["claim_id"])["metadata"]["memory_source_ref"] is None
    bound = graph.upsert_claim(**typed_claim)
    assert bound["claim_id"] == missing["claim_id"]
    revision = bound["metadata"]["memory_source_ref"]["revision"]
    item = local_memory.get_item("sample", touch=False)
    assert revision == memory_source_revision(item)
    # Pin the timestamp so that the change from false to zero depends on typed wording.
    monkeypatch.setattr("time.time", lambda: item["wording_updated_at"])
    changed = local_memory.upsert_item("sample", {"count": 0})
    assert memory_source_revision(changed) != revision
    local_memory.delete_item("sample")
    monkeypatch.setattr("time.time", lambda: item["created_at"] + 100)
    recreated = local_memory.upsert_item("sample", {"count": False})
    assert memory_source_revision(recreated) != revision
    assert (
        graph.get_claim(bound["claim_id"])["metadata"]["memory_source_ref"]["revision"]
        == revision
    )


def test_graph_write_during_source_edit_does_not_bind_replacement(
    local_memory, monkeypatch
):
    def edit_during_indexing(*args, **kwargs):
        local_memory.upsert_item("gear", "a replacement mentioning different gear")

    monkeypatch.setattr(memory, "_vectorize_memory_entry", edit_during_indexing)
    args = dict(
        key="gear",
        value="The salinity meter is in the bag.",
        graph_claims=[claim(claim_id="old-gear")],
    )
    memory.remember(
        user="test", signature=generate_signature("test", "remember", args), **args
    )
    old = local_memory._graph_store.get_claim("old-gear")
    assert old["metadata"]["memory_source_ref"] is None


def test_partial_provenance_does_not_turn_an_external_reference_into_a_memory_key(
    local_memory,
):
    args = dict(
        key="sample-note",
        value="The meter is in the satchel.",
        vectorize=False,
        graph_claims=[
            claim(claim_id="kind-only", source_kind="file"),
            claim(claim_id="id-only", source_ref="field-report.pdf"),
            claim(claim_id="wrong", source_kind="memory", source_ref="other-note"),
        ],
    )
    result = memory.remember(
        user="test", signature=generate_signature("test", "remember", args), **args
    )
    assert "2 claims (1 errors)" in result
    graph = local_memory._graph_store
    kind_only, id_only = [graph.get_claim(key) for key in ("kind-only", "id-only")]
    assert (kind_only["source_kind"], kind_only["source_ref"]) == ("file", None)
    assert (id_only["source_kind"], id_only["source_ref"]) == (None, "field-report.pdf")
    for entry in (kind_only, id_only):
        assert entry["metadata"]["memory_source_ref"]["key"] == "sample-note"
    assert graph.get_claim("wrong") is None


def test_unlinked_or_protected_source_cannot_gain_a_forged_binding(local_memory):
    graph = local_memory._graph_store
    local_memory.upsert_item(
        "private-key", "synthetic protected wording", sensitivity="protected"
    )
    private = graph.upsert_claim(
        **claim(source_kind="memory", source_ref="private-key")
    )
    assert private["metadata"]["memory_source_ref"] is None
    forged = graph.upsert_claim(
        **claim(
            source_kind="file",
            source_ref="notes.txt",
            metadata={
                "memory_source_ref": {"key": "private-key", "revision": "a" * 64}
            },
        )
    )
    assert "memory_source_ref" not in forged["metadata"]


def test_unrecognized_claim_status_cannot_turn_a_hypothesis_into_evidence(local_memory):
    graph = local_memory._graph_store
    roles = [{"role_name": "object", "value": "sample"}]
    graph.upsert_claim(
        claim_id="uncertain",
        predicate="assigned",
        roles=roles,
        epistemic_status="hypothesized",
    )
    with pytest.raises(ValueError, match="Unsupported epistemic_status"):
        graph.upsert_claim(
            claim_id="uncertain",
            predicate="assigned",
            roles=roles,
            epistemic_status="proposed",
        )
    assert graph.get_claim("uncertain")["epistemic_status"] == "hypothesized"
