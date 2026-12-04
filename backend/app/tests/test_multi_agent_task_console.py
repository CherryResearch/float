import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def add_backend_to_sys_path():
    backend_dir = Path(__file__).resolve().parents[2]
    backend_dir = str(backend_dir)
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)


@pytest.fixture
def client(add_backend_to_sys_path):
    from app.main import app

    app.state.agent_console_state = {"agents": {}, "resources": {}}
    return TestClient(app)


@pytest.mark.parametrize("url", ["/tasks/", "/api/tasks/"])
def test_retired_chain_rejects_new_plans_without_queueing(monkeypatch, client, url):
    from app.tasks import celery_app

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("A retired chain reached the broker")

    monkeypatch.setattr(celery_app, "send_task", unexpected_dispatch)
    response = client.post(url, json={"steps": [{"agent": "execute_tool"}]})
    assert response.status_code == 410
    assert "Calendar event actions" in response.json()["detail"]
    assert not client.app.state.agent_console_state["agents"]


@pytest.mark.parametrize(
    "name",
    [
        "app.tasks.execute_tool",
        "app.tasks.generate_embedding_task",
        "app.tasks.execute_etl_pipeline",
        "app.tasks.long_running_task",
    ],
)
def test_retired_worker_steps_and_explicit_retries_fail(monkeypatch, client, name):
    from app.tasks import celery_app

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("A retired step reached the broker")

    monkeypatch.setattr(celery_app, "send_task", unexpected_dispatch)
    retried = client.post("/api/celery/retry", json={"name": name, "confirm": True})
    assert retried.status_code == 410
    with pytest.raises(RuntimeError, match="retired"):
        celery_app.tasks[name].run("old argument", old=True)


def test_retrying_retired_task_by_id_stops_before_dispatch(monkeypatch, client):
    from app.tasks import celery_app

    class Inspection:
        def active(self):
            return {"worker": [{"id": "old-id", "name": "app.tasks.execute_tool"}]}

        def reserved(self):
            return {}

        def scheduled(self):
            return {}

    monkeypatch.setattr(celery_app.control, "inspect", lambda **kwargs: Inspection())
    monkeypatch.setattr(
        celery_app, "send_task", lambda *args, **kwargs: pytest.fail("dispatch")
    )
    response = client.post("/api/celery/tasks/old-id/retry", json={"confirm": True})
    assert response.status_code == 410


def test_historical_results_remain_readable_and_keep_worker_errors(monkeypatch, client):
    from app import routes
    from celery import Celery

    historical = Celery(broker="memory://", backend="cache+memory://")
    historical.backend.mark_as_done("old-success", {"ok": True})
    historical.backend.mark_as_failure("old-failure", RuntimeError("Retired task"))
    monkeypatch.setattr(routes, "celery_app", historical)
    old = client.get("/api/tasks/old-success")
    failed = client.get("/api/tasks/old-failure")
    assert old.status_code == 200
    assert old.json() == {"state": "SUCCESS", "result": {"ok": True}}
    assert failed.status_code == 200
    assert failed.json() == {"state": "FAILURE", "result": "Retired task"}
    agents = client.app.state.agent_console_state["agents"]
    assert agents["task:old-success"]["status"] == "complete"
    assert agents["task:old-failure"]["status"] == "error"


def test_agent_console_only_stops_real_delegated_tasks(monkeypatch, client):
    from app import routes

    # A chain that was submitted before task creation was retired.
    client.app.state.agent_console_state["agents"]["task:task-ctrl"] = {
        "id": "task:task-ctrl",
        "kind": "task",
        "status": "queued",
        "controls": {"available": ["stop"]},
        "provenance": {
            "task_id": "unrelated-client-task",
            "task_ids": ["task-ctrl", "task-upstream"],
        },
        "events": [],
    }
    revoked = []

    async def fake_stop_task(task_id):
        revoked.append(task_id)

    monkeypatch.setattr(routes, "_console_stop_task", fake_stop_task)

    paused = client.post("/api/agents/console/task%3Atask-ctrl/pause", json={})
    assert paused.status_code == 409
    assert "not supported" in paused.json()["detail"]

    redirected = client.post(
        "/api/agents/console/task%3Atask-ctrl/redirect",
        json={"note": "Switch this to the verifier pass.", "workflow": "default"},
    )
    assert redirected.status_code == 409
    assert "not supported" in redirected.json()["detail"]

    resumed = client.post("/api/agents/console/task%3Atask-ctrl/resume", json={})
    assert resumed.status_code == 409
    assert "not supported" in resumed.json()["detail"]

    stopped = client.post("/api/agents/console/task%3Atask-ctrl/stop", json={})
    assert stopped.status_code == 200
    assert stopped.json()["agent"]["status"] == "stopped"
    assert revoked == ["task-ctrl", "task-upstream"]
    assert "unrelated-client-task" not in revoked

    class PendingTask:
        state = "PENDING"

        def ready(self):
            return False

    monkeypatch.setattr(routes.celery_app, "AsyncResult", lambda _id: PendingTask())
    assert client.get("/api/tasks/task-ctrl").status_code == 200
    snapshot = client.get("/api/agents/console").json()
    task_agent = next(
        item for item in snapshot["agents"] if item["id"] == "task:task-ctrl"
    )
    assert task_agent["status"] == "stopped"
    assert task_agent["controls"]["available"] == []


def test_agent_console_reports_stop_transport_failures(monkeypatch, client):
    from app import routes
    from app.main import app

    app.state.agent_console_state = {
        "agents": {
            "task:task-fail": {
                "id": "task:task-fail",
                "label": "Celery task chain",
                "status": "active",
                "controls": {"available": ["stop"]},
                "provenance": {"task_id": "task-fail"},
                "events": [],
            }
        },
        "resources": {},
    }

    async def fail_stop(_task_id):
        raise RuntimeError("broker offline")

    monkeypatch.setattr(routes, "_console_stop_task", fail_stop)
    response = client.post("/api/agents/console/task%3Atask-fail/stop", json={})

    assert response.status_code == 503
    assert "broker offline" in response.json()["detail"]
    assert app.state.agent_console_state["agents"]["task:task-fail"]["status"] == (
        "active"
    )


def test_revoked_task_status_maps_to_stopped():
    from app import routes

    assert routes._task_console_status("REVOKED") == "stopped"


def test_agent_console_rejects_stop_without_celery_task_id(client):
    from app.main import app

    app.state.agent_console_state = {
        "agents": {
            "background:synthetic": {
                "id": "background:synthetic",
                "label": "Synthetic background status",
                "status": "active",
                "controls": {"available": ["stop"]},
                "events": [],
            }
        },
        "resources": {},
    }

    response = client.post(
        "/api/agents/console/background%3Asynthetic/stop",
        json={},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Stop requires a live Celery task id"


def test_agent_console_includes_celery_worker_snapshot(monkeypatch, client):
    from app import routes

    async def fake_celery_status():
        return {
            "online": True,
            "workers": ["celery@devbox"],
            "details": {
                "active": {"celery@devbox": 1},
                "scheduled": {"celery@devbox": 1},
                "reserved": {"celery@devbox": 0},
                "queues": {"celery@devbox": ["celery"]},
                "stats": {
                    "celery@devbox": {
                        "pid": 4242,
                        "uptime": 91,
                        "process_count": 4,
                        "max_concurrency": 8,
                    }
                },
            },
        }

    async def fake_celery_tasks(state="active", limit=50):
        assert state == "all"
        return {
            "state": state,
            "tasks": [
                {
                    "worker": "celery@devbox",
                    "id": "run-12345678",
                    "name": "app.tasks.execute_tool",
                    "state": "active",
                },
                {
                    "worker": "celery@devbox",
                    "id": "run-87654321",
                    "name": "app.tasks.long_running_task",
                    "state": "scheduled",
                },
            ],
        }

    monkeypatch.setattr(routes, "celery_status", fake_celery_status)
    monkeypatch.setattr(routes, "celery_tasks", fake_celery_tasks)

    snapshot = client.get("/api/agents/console")

    assert snapshot.status_code == 200
    agents = {item["id"]: item for item in snapshot.json()["agents"]}

    system_agent = agents["system:celery"]
    assert system_agent["status"] == "active"
    assert "1 worker" in system_agent["summary"]
    assert "1 active task" in system_agent["summary"]
    assert "1 scheduled task" in system_agent["summary"]

    worker_agent = agents["worker:celery@devbox"]
    assert worker_agent["label"] == "worker celery"
    assert worker_agent["status"] == "active"
    assert "queues: celery" in worker_agent["summary"]
    assert worker_agent["resources"]["pid"] == 4242
    assert [event["content"] for event in worker_agent["events"][1:]] == [
        "app.tasks.execute_tool (run-1234)",
        "app.tasks.long_running_task (run-8765)",
    ]


def test_celery_broker_probe_reports_unreachable_endpoint(monkeypatch):
    from app import routes

    def fake_create_connection(*_args, **_kwargs):
        raise OSError("refused")

    monkeypatch.setattr(routes.socket, "create_connection", fake_create_connection)

    assert (
        routes._celery_broker_unreachable_error("redis://127.0.0.1:6380/0")
        == "broker unreachable (127.0.0.1:6380)"
    )


def test_celery_broker_probe_allows_reachable_endpoint(monkeypatch):
    from app import routes

    class _SocketContext:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        routes.socket,
        "create_connection",
        lambda *_args, **_kwargs: _SocketContext(),
    )

    assert routes._celery_broker_unreachable_error("redis://127.0.0.1:6380/0") is None
