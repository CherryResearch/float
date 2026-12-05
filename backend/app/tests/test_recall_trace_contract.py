"""Model-visible recall provenance through argument parsing and continuation budgets."""

import json

import pytest
from app import routes
from app.tests.test_auto_recall_quality import build_recall_runtime
from app.tests.test_chat_continue_tool_workflows import _post_recorded_continuation
from app.utils import conversation_store
from app.utils.tool_args import normalize_and_sanitize_tool_args


def receipt(data):
    return {
        "id": "read-19",
        "name": "recall",
        "args": {"key": "North Quay schedule"},
        "status": "invoked",
        "result": routes._tool_outcome_payload("invoked", data=data, ok=True),
    }


def prompt_result(text):
    encoded = text.split("Tool result data:\n```json\n")[1].split("\n```")[0]
    return json.loads(encoded)[0]


def test_ranked_provenance_reaches_normal_chat_continuation(monkeypatch, tmp_path):
    from app import tools

    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    observed = []

    def generate(prompt, session_id, context, **kwargs):
        observed.extend(
            m["content"]
            for m in context.messages
            if (m.get("metadata") or {}).get("tool_results")
        )
        return {"text": "Schedule verified.", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", generate)
    conversation_store.save_conversation(
        "quay",
        [
            {
                "id": "q:user",
                "role": "user",
                "text": "What is the North Quay schedule?",
            },
            {
                "id": "q",
                "role": "ai",
                "text": "Checking the schedule.",
                "metadata": {"mode": "local"},
            },
        ],
    )
    anchor = {"key": "North Quay / autumn"}
    support = {"key": "certificate, phase β"}
    rows = [
        {
            "id": "chunk-72",
            "source_ref": anchor,
            "key": anchor["key"],
            "snippet": "Leaves on Monday.",
            "supporting_source": {
                "anchor_ref": anchor,
                "source_ref": support,
                "doc_id": "schedule-permit",
                "excerpt": "Permit ends January 14.",
            },
        },
        {
            "id": "schedule.pdf#p4",
            "source": "schedule.pdf",
            "snippet": "Blue service, east platform.",
        },
    ]
    response = _post_recorded_continuation(
        client,
        conversation_store,
        routes,
        json={
            "session_id": "quay",
            "message_id": "q",
            "mode": "local",
            "tools": [
                receipt(
                    {
                        "matches": rows,
                        "suggestions_detail": [
                            {
                                "source_ref": {"key": "South Quay"},
                                "snippet": "Southern service.",
                            }
                        ],
                    }
                )
            ],
        },
    )
    assert response.is_success, response.text
    data = prompt_result(observed[-1])["result"]["data"]
    memory, document = data["matches"]
    assert memory["source_ref"] == anchor
    assert memory["supporting_source"] == rows[0]["supporting_source"]
    assert document == rows[1] and "source_ref" not in document
    assert data["suggestions_detail"][0]["source_ref"] == {"key": "South Quay"}


def test_compact_recall_keeps_ranked_hits_and_exact_ids_or_explains_omission():
    rows = [
        {
            "id": f"passage-{n}",
            "source_ref": {"key": f"harbour {n}"},
            "snippet": "x" * 600 + f"marker-{n}",
        }
        for n in range(10)
    ]
    small = prompt_result(
        routes._tool_events_prompt_text(
            [receipt({"matches": rows})], result_char_budget=800
        )
    )["result"]["data"]
    hits = small["matches"]
    assert hits and [hit["source_ref"] for hit in hits] == [
        r["source_ref"] for r in rows[: len(hits)]
    ]
    assert len(hits) + small["matches_omitted"] == len(rows)
    too_large = {
        "source_ref": {"key": "long-" + "z" * 1200},
        "value": "a claimed answer",
    }
    skipped = prompt_result(
        routes._tool_events_prompt_text([receipt(too_large)], result_char_budget=800)
    )
    assert "exceeded" in skipped["note"] and "result" not in skipped


def test_source_ref_handling_preserves_opaque_keys_and_full_width_version_ids():
    key = "Cycle, β / autumn"
    directed = normalize_and_sanitize_tool_args("recall", {"source_ref": {"key": key}})[
        1
    ]
    assert directed["key"] == key and directed["mode"] == "exact"
    ref = {"key": key, "version_id": 2**53 + 1}
    assert (
        normalize_and_sanitize_tool_args("search_memory_history", {"source_ref": ref})[
            1
        ]
        == ref
    )
    assert (
        normalize_and_sanitize_tool_args(
            "search_memory_history", {**ref, "version_id": str(ref["version_id"])}
        )[1]
        == ref
    )


def test_deleted_reference_cannot_reopen_similarly_named_memory(monkeypatch, tmp_path):
    from app import tools
    from app.utils import generate_signature

    _, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    manager.upsert_item("beacon-guide-2022", "A. Hsu wrote this edition.")
    manager.upsert_item("beacon-guide-2023", "M. Otter wrote this edition.")
    _, args = normalize_and_sanitize_tool_args(
        "recall", {"source_ref": {"key": "beacon-guide-2022"}}
    )

    def open_exact():
        return manager.invoke_tool(
            "recall",
            user="reader",
            signature=generate_signature("reader", "recall", args),
            **args,
        )

    assert open_exact()["value"] == "A. Hsu wrote this edition."
    manager.delete_item("beacon-guide-2022")
    result = open_exact()
    assert result["error"] == "not_found" and "M. Otter" not in str(result)


def test_partial_knowledge_lookup_preserves_existing_evidence_and_backend_status():
    data = {
        "matches": [
            {"id": "catalog-p42", "source": "catalog", "snippet": "Green line."}
        ],
        "lookup_status": "partial",
        "unavailable_sources": ["vector"],
    }
    seen = prompt_result(routes._tool_events_prompt_text([receipt(data)]))["result"][
        "data"
    ]
    assert seen == data


def test_empty_lookup_and_false_memory_value_remain_distinct_in_model_input():
    empty = prompt_result(routes._tool_events_prompt_text([receipt(None)]))
    found = prompt_result(
        routes._tool_events_prompt_text(
            [
                receipt(
                    {
                        "key": "night service",
                        "source_ref": {"key": "night service"},
                        "value": False,
                    }
                )
            ]
        )
    )
    assert empty["result"]["data"] is None
    assert found["result"]["data"]["value"] is False
    assert found["result"]["data"]["source_ref"] == {"key": "night service"}


@pytest.mark.parametrize(
    "args",
    [
        {"key": "dock", "version_id": 0},
        {"key": "dock", "version_id": True},
        {"key": "dock", "version_id": 1.2},
        {"key": "dock", "version_id": "2e3"},
        {"key": "dock", "version_id": "1.9"},
        {"key": "dock", "version_id": 2**63},
        {"key": "dock", "id": 17},
        {"key": "dock", "source_ref": {"key": "different"}},
        {"key": "dock", "version_id": 3, "proposal_id": "edge"},
        {"source_ref": {"version_id": 1}},
    ],
)
def test_malformed_history_ref_never_broadens_or_selects_another_version(args):
    with pytest.raises(ValueError):
        normalize_and_sanitize_tool_args("search_memory_history", args)


@pytest.mark.parametrize(
    "args",
    [
        {"key": {"key": "dock"}},
        {"query": {"key": "dock"}},
        {"source_ref": {"key": "dock", "version_id": 1}},
        {"id": "chunk-72"},
    ],
)
def test_bad_current_ref_never_falls_back_to_recent_or_fuzzy(args):
    with pytest.raises(ValueError):
        normalize_and_sanitize_tool_args("recall", args)
