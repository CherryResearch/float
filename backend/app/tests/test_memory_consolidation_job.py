import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from functools import partial
from threading import Barrier
from types import SimpleNamespace

import pytest
from app.memory_consolidation_job_routes import router as job_router
from app.memory_consolidation_job_routes import run_memory_checks
from app.routes_memory_consolidation import router as review_router
from app.services.memory_consolidation_job import MemoryConsolidationJob
from app.services.work_run_store import WorkRunStore
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = "/api/memory-consolidation"


def add(job, key, value):
    with sqlite3.connect(job.path) as db:
        db.execute(
            "INSERT INTO memories(key,payload) VALUES(?,?)",
            (key, json.dumps({"value": value})),
        )


def wait_for_state(client, expected):
    deadline = time.monotonic() + 15
    while True:
        response = client.get(ROOT + "/job")
        response.raise_for_status()
        current = response.json()
        if current["state"] == expected:
            return current
        if time.monotonic() >= deadline:
            pytest.fail(f"expected {expected}, got {current}")
        time.sleep(0.03)


def test_real_job_and_review_routes_share_receipt_and_verify_decisions(tmp_path):
    from app.routes import get_agent_console
    from app.utils.event_broker import EventBroker

    @asynccontextmanager
    async def lifespan(application):
        worker = asyncio.create_task(run_memory_checks(application))
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    app = FastAPI(lifespan=lifespan)
    app.include_router(job_router, prefix="/api")
    app.include_router(review_router, prefix="/api")
    app.get("/api/agents/console")(get_agent_console)
    app.state.thought_broker = EventBroker()
    path = tmp_path / "memory.sqlite3"
    ledger = WorkRunStore(path=tmp_path / "activity.sqlite3")
    job = MemoryConsolidationJob(path, ledger=ledger)
    app.state.memory_manager = SimpleNamespace(_store_path=path)
    app.state.work_run_store = ledger
    add(job, "recipe.short", "Roast apples with cardamom")
    add(job, "menu.short", "Roast apples with cardamom")
    with TestClient(app) as client:
        assert client.get(ROOT + "/job").json() == {"state": "idle"}
        assert (
            client.post(
                ROOT + "/job", headers={"x-forwarded-for": "203.0.113.5"}
            ).status_code
            == 403
        )
        started = client.post(ROOT + "/job").json()
        waiting = wait_for_state(client, "awaiting_review")
        assert started["id"] == waiting["id"] and waiting["scanned"] == 2
        console_url = "/api/agents/console?memory_review_only=true"
        [record] = client.get(console_url).json()["agents"]
        assert record["provenance"]["task_id"] == started["id"]
        assert record["status"] == "awaiting_review"
        assert "cardamom" not in json.dumps(record)
        assert client.get(
            console_url, headers={"x-forwarded-for": "203.0.113.5"}
        ).json() == {"agents": []}
        assert client.post(ROOT + "/job").json()["id"] == started["id"]
        entries = client.get(ROOT + "/review").json()["proposals"]
        assert sorted(p["kind"] for p in entries) == ["duplicate", "tag"]
        for entry in entries:
            decision = "accept" if entry["kind"] == "duplicate" else "dismiss"
            client.post(
                f"{ROOT}/review/{entry['id']}", json={"decision": decision}
            ).raise_for_status()
        complete = wait_for_state(client, "complete")
        assert complete["id"] == started["id"] and complete["pass_number"] == 2
        assert complete["scanned"] == 4 and complete["proposed"] == 2
        assert client.get(console_url).json()["agents"][0]["status"] == "complete"
        stream, updates = client.portal.call(
            partial(app.state.thought_broker.subscribe, since=0)
        )
        assert len(updates) >= 2
        assert all(item.event == {"type": "agent_console_refresh"} for item in updates)
        client.portal.call(app.state.thought_broker.unsubscribe, stream)
        assert client.get(ROOT + "/graph").json()["total"] == 1
        assert (
            client.get(ROOT + "/review", params={"status": "dismissed"}).json()["total"]
            == 1
        )
        # Receipt publication may trail the source transaction by one worker turn.
        job.publish_receipts()
        assert ledger.count_runs(source="memory") == 1
        receipt = ledger.get_run("memory-review-" + started["id"])
        assert receipt["status"] == "complete" and receipt["source"] == "memory"
        assert "recipe.short" not in json.dumps(
            receipt
        ) and "cardamom" not in json.dumps(receipt)
        assert client.post(ROOT + "/job").json()["id"] != started["id"]
        assert client.post(f"{ROOT}/job/{started['id']}/pause").status_code == 409


def test_pause_restart_and_review_resolution_preserve_verification_pass(tmp_path):
    path = tmp_path / "memory.sqlite3"
    job = MemoryConsolidationJob(path)
    job.batch_size = 1
    add(job, "a", "A recipe for bread")
    add(job, "z", "A walnut desk")
    started = job.start()
    assert job.step() and job.status()["scanned"] == 1
    job.control(started["id"], "pause")
    resumed = MemoryConsolidationJob(path)
    resumed.batch_size = 1
    assert not resumed.step() and resumed.status()["scanned"] == 1
    resumed.control(started["id"], "resume")
    assert not resumed.step() and resumed.status()["state"] == "awaiting_review"
    resumed.control(started["id"], "pause")
    for item in resumed.engine.page()["proposals"]:
        resumed.engine.decide(item["id"], "accept")
    # This key sorts before the end-of-pass cursor. A fresh pass must see it.
    add(resumed, "before-z", "New project plan")
    assert resumed.control(started["id"], "resume")["state"] == "awaiting_review"
    while resumed.step():
        pass
    assert resumed.status()["pass_number"] == 2
    assert resumed.status()["state"] == "awaiting_review"
    assert resumed.engine.page()["proposals"][0]["source_keys"] == ["before-z"]


def test_concurrent_workers_commit_each_page_once_and_obey_budget(tmp_path):
    path = tmp_path / "memory.sqlite3"
    first = MemoryConsolidationJob(path)
    second = MemoryConsolidationJob(path)
    for index in range(6):
        add(first, str(index), f"Color sample {index}")
    for job in (first, second):
        job.batch_size = 1
        job.batch_budget = 2
    barrier = Barrier(2)

    def start_and_step(worker):
        barrier.wait(timeout=10)
        started = worker.start()
        worker.step()
        return started["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(start_and_step, [first, second]))
    assert ids[0] == ids[1] and first.status()["scanned"] == 2
    assert not first.step() and first.status()["state"] == "budget_reached"
    first.batch_budget = 8
    first.control(ids[0], "resume")
    while second.step():
        pass
    assert first.status()["state"] == "complete" and first.status()["scanned"] == 6
    assert first.engine.pending_count() == 0


def test_failed_batch_rolls_back_proposals_and_retries_same_cursor(
    tmp_path, monkeypatch
):
    job = MemoryConsolidationJob(tmp_path / "memory.sqlite3")
    add(job, "recipe", "Roast peaches")
    started = job.start()
    original = job.engine.scan_batch

    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(job.engine, "scan_batch", fail)
    assert not job.step()
    assert (
        job.status()["state"] == "error"
        and job.status()["scanned"] == 0
        and job.engine.pending_count() == 0
    )
    monkeypatch.setattr(job.engine, "scan_batch", original)
    job.control(started["id"], "resume")
    job.step()
    assert (
        job.status()["state"] == "awaiting_review" and job.engine.pending_count() == 1
    )


def test_unstarted_existing_store_is_not_modified_by_idle_poll(tmp_path):
    path = tmp_path / "unused.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unrelated(value TEXT)")
    assert not MemoryConsolidationJob.needs_tick(path, publish_receipts=True)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT name FROM sqlite_master ORDER BY name"
        ).fetchall() == [("unrelated",)]


def test_idle_waiting_poll_reads_under_writer_and_wakes_for_last_expiry(tmp_path):
    path = tmp_path / "memory.sqlite3"
    job = MemoryConsolidationJob(
        path, ledger=WorkRunStore(path=tmp_path / "activity.sqlite3")
    )
    add(job, "recipe", "Roast pears")
    job.start()
    job.step()
    assert job.status()["state"] == "awaiting_review"
    assert job.needs_tick(path, publish_receipts=True)
    job.publish_receipts()
    # A waiting database from before the expiry index needs one migration tick.
    with sqlite3.connect(path) as writer:
        writer.execute("DROP INDEX memory_pending_suggestion_expiry")
    assert job.needs_tick(path, publish_receipts=False)
    job = MemoryConsolidationJob(path, ledger=job.ledger)
    with sqlite3.connect(path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        assert not job.needs_tick(path, publish_receipts=True)
        writer.execute(
            "UPDATE consolidation_proposals SET expires_at=? WHERE status='pending'",
            (time.time() + 3600,),
        )
    assert not job.needs_tick(path, publish_receipts=False)
    with sqlite3.connect(path) as writer:
        writer.execute(
            "UPDATE consolidation_proposals SET expires_at=0 WHERE status='pending'"
        )
    assert job.needs_tick(path, publish_receipts=True)
    assert job.step()
    assert job.status()["state"] == "running"


def test_idle_paused_poll_only_wakes_for_receipt_until_resumed(tmp_path):
    path = tmp_path / "memory.sqlite3"
    job = MemoryConsolidationJob(
        path, ledger=WorkRunStore(path=tmp_path / "activity.sqlite3")
    )
    add(job, "recipe", "Roast pears")
    started = job.start()
    job.step()
    job.control(started["id"], "pause")
    add(job, "project", "Rebuild the cabinet")
    assert not job.needs_tick(path, publish_receipts=False)
    assert job.needs_tick(path, publish_receipts=True)
    job.publish_receipts()
    with sqlite3.connect(path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        assert not job.needs_tick(path, publish_receipts=True)
    assert job.control(started["id"], "resume")["state"] == "awaiting_review"
    assert job.needs_tick(path, publish_receipts=False)
    assert job.step() and job.status()["pass_number"] == 2
