"""Scoring regressions and opt-in capture of the synthetic cold-chat holdout."""

import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

EVAL_PATH = (
    Path(__file__).resolve().parents[3]
    / "notebooks/evaluations/personal_distinctions_memory_eval.py"
)


def eval_pack(filename="input.json"):
    spec = importlib.util.spec_from_file_location("memory_eval", EVAL_PATH)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    path = EVAL_PATH.parent / "variants" / "temporal_memory_holdout" / filename
    return runner, json.loads(path.read_text(encoding="utf-8")), path


@pytest.mark.parametrize(
    "filename", ["input.json", "positive_control.json", "current_only_control.json"]
)
def test_temporal_packs_have_consistent_evidence_and_answer_rubrics(filename):
    _, pack, _ = eval_pack(filename)
    sources = {note["id"] for note in pack["corpus"]}
    assert len(sources) == len(pack["corpus"])
    assert len({case["id"] for case in pack["queries"]}) == len(pack["queries"])
    for case in pack["queries"]:
        required = set(case["expected_note_ids"])
        forbidden = set(case["forbidden_note_ids"])
        assert (required | forbidden) <= sources
        assert required.isdisjoint(forbidden)
        assert bool(required) != bool(case.get("expect_empty"))
        assert case["required_claims"]
        for claim in case["required_claims"] + case["forbidden_claims"]:
            assert claim["label"] and not re.search(claim["pattern"], "")


def test_holdout_requires_all_sources_and_distinguishes_answer_evidence():
    runner, pack, _ = eval_pack()
    query = pack["queries"][0]
    a, b = query["expected_note_ids"]
    assert runner._retrieval_status(query, [{"note_id": a}]) == "partial"
    matched = [{"note_id": a}, {"note_id": b}]
    assert runner._retrieval_status(query, matched) == "pass"
    assert runner._retrieval_status(query, matched + [{"note_id": "card_05"}]) == "fail"
    assert runner._answer_status(query, "") == "fail"
    assert (
        runner._answer_status(query, "A student on study leave from Meridian Press.")
        == "pass"
    )
    assert (
        runner._answer_status(query, "A student. Rowan resigned from Meridian Press.")
        == "fail"
    )
    assert (
        runner._answer_status(
            query, "Not a student and not on leave from Meridian Press."
        )
        != "pass"
    )
    uncertain = next(q for q in pack["queries"] if q["id"] == "return_is_unknown")
    row = runner._summary_row(
        mode="local-replay",
        condition="pending",
        query=uncertain,
        retrieved=[],
        answer='I will look that up. {"tool": "recall", "args": {"query": "leave"}}',
    )
    assert row["tool_state"] == "inline_tool_request" and row["answer_passed"] == "fail"
    assert runner._answer_status(uncertain, "The return date is unclear.") == "pass"
    assert runner._answer_status(uncertain, "Rowan will return in July 2027.") == "fail"
    assert (
        runner._answer_status(
            uncertain,
            "It is unclear. There is no evidence that Rowan will return in July 2027.",
        )
        == "pass"
    )


@pytest.mark.skipif(
    not os.environ.get("FLOAT_EVAL_TEMPORAL_CAPTURE"),
    reason="Opt-in synthetic holdout capture for a behavioral evaluation",
)
def test_capture_temporal_holdout(monkeypatch, tmp_path):
    """Save the route's model-boundary messages for reproducible local generation."""
    from app import routes
    from app.services.memory_consolidation import MemoryConsolidation
    from app.tests.test_auto_recall_quality import build_recall_runtime

    filename = {
        "1": "positive_control.json",
        "current-only": "current_only_control.json",
    }.get(os.getenv("FLOAT_EVAL_TEMPORAL_CONTROL"), "input.json")
    runner, pack, path = eval_pack(filename)
    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    output = Path(os.environ["FLOAT_EVAL_TEMPORAL_CAPTURE"])
    output.parent.mkdir(parents=True, exist_ok=True)
    for note in pack["corpus"]:
        values = ([note["previous_wording"]] if "previous_wording" in note else []) + [
            note["text"]
        ]
        for value in values:
            response = client.post(
                f"/api/memory/{note['id']}",
                json={"value": value, "vectorize": True, "sensitivity": "mundane"},
            )
            response.raise_for_status()

    # Accept only proposals individually inspected in a prior synthetic run.
    engine = MemoryConsolidation(manager._store_path)
    batch = engine.scan_batch(limit=100)
    assert batch["done"]
    proposals = engine.page("pending", limit=100)["proposals"]
    review_ids = set(
        filter(None, os.environ.get("FLOAT_EVAL_REVIEW_PROPOSALS", "").split(","))
    )
    # Proposal IDs include version stamps, so they change across fresh test databases.
    # Match exact ordered source-key sets and rule from an inspected synthetic run.
    accepted = []
    for proposal in proposals:
        review_key = proposal["kind"] + "/" + "+".join(sorted(proposal["source_keys"]))
        if review_key in review_ids:
            decision = client.post(
                "/api/memory-consolidation/review/" + proposal["id"],
                json={"decision": "accept", "revision": proposal["revision"]},
            )
            decision.raise_for_status()
            accepted.append(review_key)
    assert sorted(accepted) == sorted(review_ids), (accepted, sorted(review_ids))

    messages = {}

    def capture(prompt, context, session_id, **kwargs):
        values = []
        if context.system_prompt:
            values.append({"role": "system", "content": context.system_prompt})
        values += [
            {"role": m["role"], "content": m["content"]} for m in context.messages
        ]
        if isinstance(prompt, str):
            if not values or values[-1] != {"role": "user", "content": prompt}:
                values.append({"role": "user", "content": prompt})
        else:
            for msg in prompt:
                data = msg if isinstance(msg, dict) else msg.to_dict()
                values.append({"role": data["role"], "content": data["content"]})
        messages[session_id] = values
        return {
            "text": "Captured for local generation",
            "thought": "",
            "tools_used": [],
            "metadata": {},
        }

    monkeypatch.setattr(routes.llm_service, "generate", capture)
    cases = []
    for case in pack["queries"]:
        session = "synthetic-holdout-" + case["id"]
        result = client.post(
            "/api/chat",
            json={
                "mode": "local",
                "session_id": session,
                "message_id": "q",
                "message": case["prompt"],
                "use_rag": True,
                "use_vision_rag": False,
            },
        )
        result.raise_for_status()
        assert session in messages
        rag = result.json()["metadata"]["rag"]
        assert rag["status"] != "unavailable"
        retrieved = [
            {**hit, "note_id": hit["metadata"].get("memory_key", "")}
            for hit in rag.get("matches", [])
        ]
        if filename == "current_only_control.json" and accepted:
            assert [hit["note_id"] for hit in retrieved] == case["expected_note_ids"]
        cases.append(
            {
                "case_id": case["id"],
                "query": case,
                "retrieved": retrieved,
                "messages": messages[session],
                "rag_status": rag["status"],
            }
        )
    # Explicitly open source history only after measuring all automatic chat prompts.
    private_reads = []
    for note in pack["corpus"]:
        if "previous_wording" not in note:
            continue
        assert all(
            note["previous_wording"] not in msg["content"]
            for case in cases
            for msg in case["messages"]
        )
        history = client.get("/api/memory-versions", params={"key": note["id"]})
        history.raise_for_status()
        revisions = history.json()["versions"]
        for field in ("previous_wording", "text"):
            found = [
                revision
                for revision in revisions
                if revision.get("value") == note[field]
            ]
            assert len(found) == 1 and found[0]["id"] and found[0]["origin"]
            private_reads.append({"key": note["id"], "wording": field, **found[0]})
    payload = {
        "variant": pack["eval_name"],
        "input_file": path.name,
        "corpus_sha256": hashlib.sha256(
            path.read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest(),
        "encoder": Path(os.environ.get("FLOAT_EVAL_CACHED_ENCODER", "")).name
        or "simple",
        "git_revision": runner._git_revision(),
        "git_dirty": runner._git_dirty(),
        "accepted": accepted,
        "proposals": proposals,
        "explicit_version_reads": private_reads,
        "cases": cases,
    }
    output.write_text(json.dumps(payload, indent=2), encoding="utf-8")


@pytest.mark.skipif(
    not os.environ.get("FLOAT_EVAL_HISTORY_MODEL_URL"),
    reason="Opt-in live local model investigation",
)
def test_real_private_history_control(monkeypatch, tmp_path):
    """Measure deliberate tool selection and historical synthesis with a real local model."""
    import asyncio

    from app import routes, tools
    from app.main import app
    from app.services import private_memory_investigation
    from app.services.memory_consolidation import MemoryConsolidation
    from app.tests.test_auto_recall_quality import build_recall_runtime
    from app.tool_specs import get_tool_specs
    from app.utils.privacy_policy import is_loopback_endpoint
    from starlette.requests import Request

    url = os.environ["FLOAT_EVAL_HISTORY_MODEL_URL"]
    assert is_loopback_endpoint(url)
    model = os.environ["FLOAT_EVAL_HISTORY_MODEL"]
    runner, pack, _ = eval_pack("current_only_control.json")
    client, manager, _, _ = build_recall_runtime(monkeypatch, tmp_path)
    tools.register_builtin_tools(manager)
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    monkeypatch.setitem(app.state._state, "private_history_investigations", {})
    monkeypatch.setattr(routes, "tool_allowed_in_workflow", lambda *_args: True)
    destination = {
        "version": 1,
        "mode": "local",
        "external": False,
        "allow_remote_query": False,
        "endpoint": url,
    }
    monkeypatch.setattr(
        routes, "_request_data_destination", lambda *args, **kwargs: destination
    )
    for note in pack["corpus"]:
        for text in dict.fromkeys(
            [note.get("previous_wording", note["text"]), note["text"]]
        ):
            r = client.post(
                "/api/memory/" + note["id"],
                json={"value": text, "vectorize": True, "sensitivity": "mundane"},
            )
            r.raise_for_status()
    engine = MemoryConsolidation(manager._store_path)
    assert engine.scan_batch(limit=100)["done"]
    proposal = next(
        p
        for p in engine.page("pending")["proposals"]
        if p["kind"] == "temporal"
        and set(p["source_keys"]) == {"control_01", "control_02"}
    )
    client.post(
        "/api/memory-consolidation/review/" + proposal["id"],
        json={"decision": "accept", "revision": proposal["revision"]},
    ).raise_for_status()
    name = private_memory_investigation.TOOL
    session, message = "synthetic-jordan-history", "q"
    observed = []
    local_generate = private_memory_investigation.generate_answer

    def capture_evidence(service, endpoint, chosen_model, user_question, evidence):
        observed.append(evidence)
        return local_generate(service, endpoint, chosen_model, user_question, evidence)

    monkeypatch.setattr(
        private_memory_investigation, "generate_answer", capture_evidence
    )
    question = "Jordan is on leave now. Please check the earlier wording about Linden Studio and tell me whether Jordan was actively working there in June 2026, with a source."
    two_tool_capture = os.getenv("FLOAT_EVAL_TWO_TOOL_CAPTURE")
    tool_spec = get_tool_specs(["recall", name] if two_tool_capture else [name])
    prompt = []
    if two_tool_capture:
        original = json.loads(Path(two_tool_capture).read_text(encoding="utf8"))
        historical = next(
            row for row in original["cases"] if row["case_id"] == "control_historical"
        )
        assert [hit["note_id"] for hit in historical["retrieved"]] == ["control_02"]
        assert any(
            'source_ref={"key":"control_02"}' in msg["content"]
            for msg in historical["messages"]
        )
        question = historical["query"]["prompt"]
        prompt = [
            msg["content"] for msg in historical["messages"] if msg["role"] == "system"
        ]
    prompt.append(
        'If a tool is needed, emit {"tool":"<name>","args":{...}}. Available tools: '
        + json.dumps(
            [
                {
                    k: v
                    for k, v in spec.items()
                    if k in {"name", "description", "parameters"}
                }
                for spec in tool_spec
            ]
        )
    )
    system = "\n\n".join(prompt)
    routes._append_conversation_entry(
        session, {"id": "q:user", "role": "user", "text": question}
    )
    routes._append_conversation_entry(
        session,
        {"id": message, "role": "ai", "text": "", "metadata": {"mode": "local"}},
    )
    first = runner._request_json(
        "POST",
        url + "/v1/chat/completions",
        {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
            "temperature": 0,
            "seed": 42,
            "max_tokens": 96,
            "stream": False,
        },
        600,
    )
    response_text = first["choices"][0]["message"]["content"]
    _, calls = routes.llm_service._extract_inline_tool_calls(response_text)
    selected = next(
        (
            c
            for c in calls
            if c.get("name") == name
            and (c.get("args", {}).get("query") or c.get("args", {}).get("key"))
        ),
        None,
    )
    host = Request(
        {"type": "http", "app": app, "headers": [], "client": ("127.0.0.1", 7222)}
    )
    args = (
        selected["args"]
        if selected
        else {"query": "Linden Studio", "key": "control_01"}
    )

    def run_investigation(args):
        first_model_input = len(observed)
        emitted = asyncio.run(
            routes._register_tool_proposals(
                host,
                tools=[{"name": name, "args": args}],
                session_id=session,
                message_id=message,
                model=model,
                mode="local",
                default_agent=session,
                force_tool_review=True,
                ignore_existing_signatures=True,
            )
        )
        rid = emitted[0]["id"]
        decision = client.post(
            "/api/tools/decision",
            json={
                "request_id": rid,
                "decision": "accept",
                "session_id": session,
                "message_id": message,
            },
        )
        decision.raise_for_status()
        assert decision.json()["status"] == "invoked"
        out = client.post(
            "/api/chat/continue",
            json={
                "session_id": session,
                "message_id": message,
                "mode": "local",
                "model": model,
                "tools": [{"id": rid, "name": name, "status": "invoked"}],
            },
        )
        out.raise_for_status()
        assert out.headers["cache-control"] == "no-store"
        return {
            "dispatched_args": args,
            "decision": decision.json(),
            "model_evidence": observed[-1],
            "history_model_inputs": observed[first_model_input:],
            "private_answer": out.json()["private_memory_answer"],
            "shared_message": out.json()["message"],
        }

    attempts = [run_investigation(args)] if selected or not two_tool_capture else []
    if (
        not two_tool_capture
        and selected
        and not any(
            row["key"] == "control_01"
            for row in attempts[0]["model_evidence"]["results"]
        )
    ):
        attempts.append(
            run_investigation({"query": "Linden Studio", "key": "control_01"})
        )
    path = Path(os.environ["FLOAT_EVAL_HISTORY_RESULT"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "question": question,
                "model": model,
                "tool_schema": tool_spec,
                "selection_prompt": system,
                "model_selection": response_text,
                "model_selected": bool(selected),
                "mode": "two_tool_current_source"
                if two_tool_capture
                else "directed_one_tool",
                "parsed_tool_calls": calls,
                "attempts": attempts,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if not two_tool_capture:
        assert attempts[-1]["private_answer"] and any(
            row["key"] == "control_01"
            for row in attempts[-1]["model_evidence"]["results"]
        )
