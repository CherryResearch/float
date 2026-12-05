"""Rank the same eligible document and memory evidence without a model."""

from copy import deepcopy

import pytest
from app.services.recall_ranking import rank_source_evidence


def test_multiple_projects_by_one_owner_across_document_and_memory():
    memory = {
        "text": "Suri Vale keeps the access tag for Flint Relay in a green sleeve.",
        "metadata": {"memory_key": "m1"},
    }
    document = {
        "text": "Suri Vale filed the access tag in a blue sleeve.",
        "metadata": {"knowledge_id": "d1", "title": "Flint Ledger"},
    }
    other_owner = {
        "text": "Ansel Vale filed the access tag in a yellow sleeve.",
        "metadata": {"title": "Flint Ledger"},
    }
    hits = [other_owner, memory, document]
    snapshot = deepcopy(hits)
    assert rank_source_evidence(
        "where is suri vale's flint ledger access tag?", hits
    ) == [document]
    assert rank_source_evidence("Suri Vale's Flint Relay access tag?", hits) == [memory]
    assert hits == snapshot


@pytest.mark.parametrize(
    "query",
    [
        "Compare the access tags for Flint Relay and Flint Ledger.",
        "Which access tag was filed apart from Flint Ledger?",
    ],
)
def test_comparison_and_exclusion_can_use_sibling_sources(query):
    hits = [{"text": "Flint Ledger access tag."}, {"text": "Flint Relay access tag."}]
    assert rank_source_evidence(query, hits) == hits


def test_specific_compound_outweighs_owner_and_incidental_mentions():
    queue = {
        "text": "Ira Egan moved the estuary survey queue. An index is a separate item."
    }
    index = {"text": "Ira Egan filed the estuary survey index in the round tin."}
    unrelated_facet = {"text": "The cabinet code changed last Tuesday."}
    paraphrase = {"text": "The coastal catalogue is in the round tin."}
    hits = [queue, unrelated_facet, paraphrase, index]
    assert rank_source_evidence(
        "Where is Ira Egan's estuary survey index and what is the cabinet code?", hits
    ) == [index, unrelated_facet, paraphrase, queue]


def test_graph_evidence_and_reviewed_support_survive_conflicting_wording():
    anchor = {"text": "The Oriel Gate receiver accepts the violet badge."}
    sibling = "The Oriel Wharf receiver accepts the white badge."
    graph = {"text": sibling, "metadata": {"retrieved_via": "graph"}}
    support = {"text": sibling, "metadata": {"retrieved_via": "supporting_source"}}
    assert rank_source_evidence(
        "Oriel Gate receiver badge?", [graph, support, anchor]
    ) == [graph, support, anchor]


def test_title_and_body_boundaries_never_manufacture_query_phrases():
    sparse = {"text": "Tara Monk ordered the lichen."}
    split = {
        "text": "Tara Monk packed a lichen.",
        "metadata": {"title": "sample spool"},
    }
    assert rank_source_evidence("Tara Monk's lichen sample?", [sparse, split]) == [
        sparse,
        split,
    ]


def test_related_compounds_keep_only_the_requested_item_and_independent_evidence():
    manifest = {"text": "Ivo Rusk marked the Bracken cargo manifest in violet ink."}
    ledger = {
        "text": "Ivo Rusk marked the Bracken specimen ledger in blue ink. A cargo manifest is usually violet."
    }
    corroboration = {"text": "All the Bracken paperwork lives at the weighbridge."}
    graph = {"text": ledger["text"], "metadata": {"retrieved_via": "graph"}}
    hits = [ledger, corroboration, graph, manifest]
    actual = rank_source_evidence(
        "What ink did Ivo Rusk use on the bracken cargo manifest?", hits
    )
    assert manifest in actual and ledger not in actual
    assert corroboration in actual and graph in actual
    reverse = rank_source_evidence(
        "What ink did Ivo Rusk use on the Bracken specimen ledger?", hits
    )
    assert ledger in reverse and manifest not in reverse


@pytest.mark.parametrize(
    "question",
    [
        "Where are the Bracken cargo manifest and the Bracken specimen ledger?",
        "Where are the Bracken cargo manifest and specimen ledger?",
        "Which is stored separately from the Bracken cargo manifest, not with it?",
    ],
)
def test_questions_covering_more_than_one_compound_preserve_the_records(question):
    sources = [
        {"text": "We have the Bracken cargo manifest."},
        {
            "metadata": {"title": "Bracken specimen ledger"},
            "text": "It is at the mill.",
        },
    ]
    assert len(rank_source_evidence(question, sources)) == 2


def test_unconfirmed_compound_does_not_hide_aliases_or_other_items():
    generic = {"text": "The Finch sensor was recalibrated."}
    other = {"text": "The technician moved the Finch cargo gauge to the store."}
    assert rank_source_evidence(
        "What happened to the Finch specimen probe?", [generic, other]
    ) == [generic, other]


def test_same_stem_in_document_titles_and_prose_predicates():
    map_doc = {
        "metadata": {"title": "Plover flood map"},
        "text": "The eastern catchment is shaded.",
    }
    log_doc = {
        "metadata": {"title": "Plover flood log"},
        "text": "Gauge readings are hourly.",
    }
    assert rank_source_evidence("Open the Plover flood log.", [map_doc, log_doc]) == [
        log_doc
    ]
    spring = {"text": "The Plover survey began in April."}
    autumn = {"text": "The Plover survey ended in October."}
    assert rank_source_evidence(
        "When the Plover survey began, what did it cover?", [spring, autumn]
    ) == [spring, autumn]
