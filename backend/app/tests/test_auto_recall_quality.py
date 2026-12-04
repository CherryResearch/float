"""Cold chat source selection with real memory writes and a no-model reply."""

import importlib.util
import json
import os
import sqlite3
from pathlib import Path

import pytest
from app import routes
from app.base_services import MemoryManager
from app.main import app
from app.services import rag_service
from app.services.memory_consolidation import MemoryConsolidation
from app.services.recall_ranking import distinguish_named_memories
from fastapi.testclient import TestClient

EVAL_PATH = (
    Path(__file__).resolve().parents[3]
    / "notebooks/evaluations/personal_distinctions_memory_eval.py"
)


def build_recall_runtime(monkeypatch, tmp_path):
    from app.services import rag_provider
    from app.utils import conversation_store

    sqlite_path = tmp_path / "memory.sqlite3"
    sqlite_path.touch()
    conversations = tmp_path / "conversations"
    conversations.mkdir()
    monkeypatch.setattr(conversation_store, "CONV_DIR", conversations)
    monkeypatch.setattr(routes.llm_service, "contexts", {})
    # Exercise retrieval without discovering or launching an inference provider.
    monkeypatch.setattr(
        routes, "_effective_provider_for_runtime", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        routes, "_resolve_provider_inference_target_or_none", lambda *a, **kw: None
    )
    manager = MemoryManager({"memory_store_path": str(sqlite_path)})
    monkeypatch.setattr(
        rag_service.RAGService,
        "_init_backend",
        lambda self, *args: rag_service._InMemoryBackend(
            self.class_name, self._embed_text
        ),
    )
    encoder = os.getenv("FLOAT_EVAL_CACHED_ENCODER")
    if encoder:
        assert Path(
            encoder
        ).is_dir(), "Pass a local sentence-transformer snapshot directory"
    service = rag_service.RAGService(
        embedding_model=f"local:{encoder}" if encoder else "simple",
        sqlite_path=str(sqlite_path),
    )
    if encoder:
        assert service.load_embedding_runtime()[
            "loaded"
        ], "Requested encoder failed to load"
    monkeypatch.setattr(routes, "_get_rag_service", lambda: service)
    monkeypatch.setattr(
        rag_provider, "get_rag_service", lambda *args, **kwargs: service
    )
    monkeypatch.setattr(app.state, "memory_manager", manager)
    monkeypatch.setitem(app.state.config, "rag_chat_min_similarity", 0.45)
    captured = {}

    def capture_reply(prompt, session_id, context, **kwargs):
        captured[session_id] = [
            message["content"]
            for message in context.messages
            if (message.get("metadata") or {}).get("ephemeral")
            and (message.get("metadata") or {}).get("rag")
        ]
        return {"text": "Test reply", "thought": "", "tools_used": [], "metadata": {}}

    monkeypatch.setattr(routes.llm_service, "generate", capture_reply)
    return TestClient(app), manager, service, captured


def invoke_chat_recall(client, monkeypatch, session, question, tool_args):
    """Exercise the advertised chat proposal through its signed host decision."""
    with monkeypatch.context() as local:
        local.setattr(
            routes.llm_service,
            "generate",
            lambda *args, **kwargs: {
                "text": "",
                "thought": "",
                "metadata": {},
                "tools_used": [{"name": "recall", "args": tool_args}],
            },
        )
        reply = client.post(
            "/api/chat",
            json={
                "session_id": session,
                "message_id": "q",
                "mode": "local",
                "message": question,
                "force_tool_review": True,
                "use_rag": False,
            },
        )
    reply.raise_for_status()
    (proposal,) = reply.json()["tools_used"]
    resolved = client.post(
        "/api/tools/decision",
        json={
            "request_id": proposal["id"],
            "decision": "accept",
            "session_id": session,
            "message_id": "q",
        },
    )
    resolved.raise_for_status()
    result = resolved.json()
    assert result["status"] == "invoked", result
    return proposal, result["result"]["data"]


def test_chat_recall_uses_originating_question_for_empty_hybrid_call(
    recall_runtime, monkeypatch
):
    from app import tools

    client, manager, _, _ = recall_runtime
    tools.register_builtin_tools(manager)
    manager.upsert_item("bike", "The bicycle is in locker nine.")
    question = "What do you remember?"
    for session, supplied in (
        ("empty-args", {}),
        ("legacy-empty", {"key": "", "mode": "hybrid"}),
    ):
        proposed, data = invoke_chat_recall(
            client, monkeypatch, session, question, supplied
        )
        assert proposed["args"]["query"] == question
        assert [(row["source_ref"], row["snippet"]) for row in data["matches"]] == [
            ({"key": "bike"}, "The bicycle is in locker nine.")
        ]
    _, missing = invoke_chat_recall(
        client, monkeypatch, "empty-exact", question, {"key": "", "mode": "exact"}
    )
    assert missing["error"] in {"not_found", "missing_key"} and "matches" not in missing
    _, exact = invoke_chat_recall(
        client,
        monkeypatch,
        "directed-key",
        "Open the bike note.",
        {"query": "memory_key:bike"},
    )
    assert exact == {
        "key": "bike",
        "source_ref": {"key": "bike"},
        "value": "The bicycle is in locker nine.",
    }


@pytest.fixture
def recall_runtime(monkeypatch, tmp_path):
    return build_recall_runtime(monkeypatch, tmp_path)


def test_cold_chat_recall_pack(recall_runtime):
    client, _, _, captured = recall_runtime
    spec = importlib.util.spec_from_file_location("recall_eval", EVAL_PATH)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    config = json.loads(runner.INPUT_PATH.read_text(encoding="utf-8"))
    for note in config["corpus"]:
        endpoint = f"/api/memory/{note['id']}"
        payload = {
            "value": note.get("previous_text", note["text"]),
            "hint": note["hint"],
            "vectorize": True,
            "sensitivity": "mundane",
        }
        assert client.post(endpoint, json=payload).is_success
        if note.get("previous_text"):
            assert client.post(
                endpoint, json={**payload, "value": note["text"]}
            ).is_success
        if note.get("archived"):
            assert client.post(
                endpoint + "/archive", json={"archived": True}
            ).is_success

    failures = []
    for case in config["queries"]:
        response = client.post(
            "/api/chat",
            json={
                "message": case["prompt"],
                "session_id": case["id"],
                "message_id": "q",
                "use_rag": True,
                "use_vision_rag": False,
            },
        )
        assert response.is_success, response.text
        rag = response.json()["metadata"].get("rag") or {}
        matches = [
            {**match, "note_id": match["metadata"].get("memory_key")}
            for match in rag.get("matches", [])
        ]
        rank = runner._target_rank(case["expected_note_ids"], matches)
        verdict = runner._retrieval_status(case, matches)
        methods = {
            method
            for row in matches
            for method in (
                row["metadata"].get("retrieval_methods")
                or [row["metadata"].get("retrieved_via") or "vector"]
            )
        }
        print(
            f"{case['id']}: {verdict}, target rank {rank}, {len(matches)} sources, {sorted(methods)}"
        )
        if os.getenv("FLOAT_EVAL_CACHED_ENCODER") and case["expected_note_ids"]:
            assert (
                "vector" in methods
            ), "Requested semantic encoder must produce the evidence"
        if verdict != "pass" or rag.get("status") == "unavailable":
            failures.append((case["id"], verdict, [row["note_id"] for row in matches]))
        # Observe the model boundary separately from the response receipt.
        prompt_context = "\n".join(captured[case["id"]])
        assert bool(matches) == bool(prompt_context)
        for wrong in case.get("forbidden_source_text", []):
            assert wrong not in prompt_context
    assert not failures, failures


def test_reviewed_exact_link_frees_one_chat_slot_until_reopened(
    recall_runtime, monkeypatch
):
    client, manager, _, captured = recall_runtime
    monkeypatch.setitem(app.state.config, "rag_chat_top_k", 2)
    wording = "My cobalt spectrometer uses the sapphire calibration card."
    extra = "The cobalt spectrometer calibration kit is on the lower shelf."
    for key, value in [
        ("alpha-note", wording),
        ("beta-note", wording),
        ("gamma-note", extra),
    ]:
        assert client.post(
            f"/api/memory/{key}", json={"value": value, "vectorize": True}
        ).is_success

    def query(session, *, mode="local", headers=None):
        response = client.post(
            "/api/chat",
            json={
                "message": "What is my cobalt spectrometer calibration card?",
                "message_id": "q",
                "session_id": session,
                "use_rag": True,
                "use_vision_rag": False,
                "mode": mode,
            },
            headers=headers,
        )
        assert response.is_success, response.text
        rag = response.json()["metadata"]["rag"]
        assert rag["status"] == "matched"
        assert "consolidation" not in str(rag) and "same_content_as" not in str(
            captured[session]
        )
        return [hit["metadata"]["memory_key"] for hit in rag["matches"]]

    store = MemoryConsolidation(manager._store_path)
    store.scan_batch()
    proposal = next(
        p
        for p in client.get("/api/memory-consolidation/review").json()["proposals"]
        if p["kind"] == "duplicate"
    )
    before = query("pending-link")
    assert set(before) == {"alpha-note", "beta-note"}
    endpoint = "/api/memory-consolidation/review/" + proposal["id"]
    accepted = client.post(
        endpoint, json={"decision": "accept", "revision": proposal["revision"]}
    )
    assert accepted.is_success, accepted.text
    assert query("accepted-link") == [before[0], "gamma-note"]
    assert extra in str(captured["accepted-link"])
    assert query("external-link", mode="api") == before
    assert (
        query("remote-client-link", headers={"Sec-Fetch-Site": "cross-site"}) == before
    )
    reopened = client.post(
        endpoint,
        json={
            "decision": "reopen",
            "revision": accepted.json()["proposal"]["revision"],
        },
    )
    assert reopened.is_success and query("reopened-link") == before


def test_duplicate_lookup_leaves_missing_partial_and_legacy_graphs_untouched(tmp_path):
    path = tmp_path / "missing.sqlite3"
    lookup = MemoryConsolidation.reviewed_duplicate_neighbors
    assert lookup(path, ["a", "b"]) == {} and not path.exists()
    path.touch()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE consolidation_proposals(id TEXT PRIMARY KEY)")
    original = path.read_bytes()
    assert lookup(path, ["a", "b"]) == {} and path.read_bytes() == original
    assert lookup(tmp_path / "legacy.json", ["a", "b"]) == {}


def test_query_with_named_siblings_preserves_aliases_and_comparisons():
    def note(text):
        return {"text": text, "metadata": {"memory_key": "note"}}

    carmen = note("Carmen Bell joined the wildlife survey.")
    cora = note("Cora Bell joined the wildlife survey.")
    alias = note("Carmen joined from the museum.")
    shared = note("Both surveys use the same maps.")
    notes = [cora, carmen, alias, shared]
    assert distinguish_named_memories("when did carmen bell join?", notes) == [
        carmen,
        alias,
        shared,
    ]
    assert distinguish_named_memories("When did Carmen Bell join?", notes) == [
        carmen,
        alias,
        shared,
    ]
    assert (
        distinguish_named_memories("Compare Carmen Bell with Cora Bell.", notes)
        == notes
    )
    assert (
        distinguish_named_memories("When does the wildlife survey start?", notes)
        == notes
    )
    assert distinguish_named_memories("Where is Loren Bell?", notes) == notes


def test_chat_only_uses_current_source_even_when_question_is_historical(
    recall_runtime, monkeypatch
):
    client, manager, _, captured = recall_runtime
    monkeypatch.setitem(app.state.config, "rag_chat_top_k", 3)
    monkeypatch.setitem(app.state.config, "rag_chat_min_similarity", 0.1)
    client.post(
        "/api/memory/work-spring",
        json={"value": "Robin works at Chestnut Mill.", "vectorize": True},
    ).raise_for_status()
    for key, value in [
        ("work-spring", "As of May 2024, Robin works at Oriole Studio."),
        (
            "work-fall",
            "As of September 2024, Robin is on leave from Oriole Studio to attend Moss MDS.",
        ),
    ]:
        client.post(
            f"/api/memory/{key}", json={"value": value, "vectorize": True}
        ).raise_for_status()
    engine = MemoryConsolidation(manager._store_path)
    for _ in range(4):
        if engine.scan_batch()["done"]:
            break
    queue = "/api/memory-consolidation/review"
    job_change = next(
        row for row in client.get(queue).json()["proposals"] if row.get("temporal")
    )
    endpoint = queue + "/" + job_change["id"]

    def ask(session, question, **kwargs):
        response = client.post(
            "/api/chat",
            json={
                "mode": "local",
                "message": question,
                "session_id": session,
                "message_id": "q",
                "use_rag": True,
                "use_vision_rag": False,
                **kwargs,
            },
        )
        response.raise_for_status()
        return response.json()["metadata"]["rag"].get("matches", [])

    current = "What is Robin's employment status at Oriole Studio now?"

    def keys(session, question, **kwargs):
        return {
            hit["metadata"]["memory_key"] for hit in ask(session, question, **kwargs)
        }

    def past_lookup(session):
        from app import tools

        tools.register_builtin_tools(manager)
        question = "Where did Robin work in June 2024?"
        with monkeypatch.context() as local:
            local.setattr(
                routes.llm_service,
                "generate",
                lambda *a, **kw: {
                    "text": "",
                    "thought": "",
                    "metadata": {},
                    "tools_used": [{"name": "recall", "args": {"query": question}}],
                },
            )
            response = client.post(
                "/api/chat",
                json={
                    "mode": "local",
                    "session_id": session,
                    "message_id": "q",
                    "message": question,
                    "use_rag": True,
                    "force_tool_review": True,
                },
            )
        response.raise_for_status()
        (opened,) = response.json()["tools_used"]
        return opened

    # New evidence is a proposal until the user approves that exact relationship.
    assert keys("pending", current) == {"work-spring"}
    assert past_lookup("pending-history")["name"] == "recall"
    client.post(
        endpoint, json={"decision": "accept", "revision": job_change["revision"]}
    ).raise_for_status()
    opened = past_lookup("reviewed-history")
    assert opened["name"] == "search_memory_history" and opened["args"] == {}
    investigation = app.state.private_history_investigations[opened["id"]]
    assert investigation.args == {"key": "work-fall"} and not investigation.approved
    client.post(
        "/api/tools/decision", json={"request_id": opened["id"], "decision": "deny"}
    ).raise_for_status()
    saved = routes._saved_terminal_tool_event(
        app, opened, session_id="reviewed-history", message_id="q"
    )
    assert saved and saved["status"] == "denied", saved
    _, saved_scope = routes._lookup_message_capability_scope("reviewed-history", "q")
    assert "recall" in saved_scope["tool_names"], saved_scope
    response = client.post(
        "/api/chat/continue",
        json={
            "session_id": "reviewed-history",
            "message_id": "q",
            "mode": "local",
            "tools": [{"id": opened["id"], "name": opened["name"], "status": "denied"}],
        },
    )
    assert response.is_success, response.text
    for session, question in (
        ("current", current),
        ("past", "What was Robin's employment status at Oriole Studio in May 2024?"),
        ("original", "What did I originally say about Robin's job at Oriole Studio?"),
    ):
        assert keys(session, question) == {"work-fall"}
        assert 'source_ref={"key":"work-fall"}' in captured[session][0]
        assert "call recall with the user's full question" in captured[session][0]
        assert "Robin works at Oriole" not in str(captured[session])
        assert "Chestnut Mill" not in str(captured[session])
    assert keys("hosted", current, mode="api") == {"work-fall"}
    assert "source_ref=" not in str(captured["hosted"])
    assert "search_memory_history" not in str(captured["hosted"])
    assert ask("ref-receipt", current)[0]["source_ref"] == {"key": "work-fall"}
    from app.tools import memory as memory_tools
    from app.utils import generate_signature

    monkeypatch.setattr(memory_tools, "_MANAGER", manager)

    def tool_recall(key):
        args = {"key": key, "mode": "memory"}
        return memory_tools.recall(
            **args,
            user="tester",
            signature=generate_signature("tester", "recall", args),
        )

    assert tool_recall("work-spring")["error"] == "not_current"
    assert "on leave" in tool_recall("work-fall")
    assert "work-spring" not in str(tool_recall(""))
    assert "Chestnut Mill" in str(
        client.get("/api/memory-versions", params={"key": "work-spring"}).json()[
            "versions"
        ]
    )
    # A newly saved competing note in the reviewed relationship cannot take
    # over during the interval before the worker's next pass.
    client.post(
        "/api/memory/work-conflict",
        json={
            "value": "As of September 2024, Robin works at Oriole Studio.",
            "vectorize": True,
        },
    ).raise_for_status()
    assert keys("before-next-pass", current) == {"work-fall"}
    client.delete("/api/memory/work-conflict").raise_for_status()
    client.post(endpoint, json={"decision": "reopen"}).raise_for_status()
    assert keys("reopened", current) == {"work-spring"}


def test_stale_index_uses_current_memory_value_and_failed_lookup_is_visible(
    recall_runtime, monkeypatch
):
    client, manager, service, captured = recall_runtime
    assert client.post(
        "/api/memory/desk",
        json={
            "value": "The studio desk uses red lacquer.",
            "vectorize": True,
        },
    ).is_success
    # Simulate a corrected source whose index refresh has not completed.
    manager.upsert_item("desk", "The studio desk now uses beeswax.")
    request = {
        "message": "What is my studio desk finish?",
        "message_id": "q",
        "use_vision_rag": False,
        "session_id": "stale-projection",
    }
    receipt = client.post("/api/chat", json=request).json()["metadata"]["rag"]
    assert receipt["status"] == "matched"
    assert "beeswax" in receipt["matches"][0]["text"]
    assert "red lacquer" not in str(captured["stale-projection"])

    manager.upsert_item("desk", "The room has been repurposed for kayaking.")
    response = client.post(
        "/api/chat",
        json={
            **request,
            "message": "What about red lacquer?",
            "session_id": "obsolete-hit",
        },
    )
    assert response.json()["metadata"]["rag"]["status"] == "empty"
    assert captured["obsolete-hit"] == []

    manager.upsert_item("desk", "The studio desk uses red lacquer.")
    manager.update_item_fields("desk", {"rag_excluded": True})
    response = client.post(
        "/api/chat", json={**request, "session_id": "source-excluded"}
    )
    assert response.json()["metadata"]["rag"]["status"] == "empty"

    # Simulate a failed mirror deletion after the user removed the memory
    # from the search index. The raw record stays available by exact key.
    manager.store["desk"].update(
        rag_excluded=False, vectorize=False, vectorized_at=None, rag_doc_id=None
    )
    response = client.post("/api/chat", json={**request, "session_id": "stale-opt-out"})
    assert response.json()["metadata"]["rag"]["status"] == "empty"

    def broken_index(*args, **kwargs):
        raise RuntimeError("synthetic offline index")

    monkeypatch.setattr(service.backend, "query", broken_index)
    response = client.post("/api/chat", json={**request, "session_id": "failed-lookup"})
    assert response.is_success
    assert response.json()["metadata"]["rag"]["status"] == "unavailable"
    assert captured["failed-lookup"] == []
