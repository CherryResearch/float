"""Check the resolved Compose deployment without a daemon or an installed Float."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def render_compose(tmp_path, monkeypatch):
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI is unavailable")
    for key in list(os.environ):
        if key.startswith("COMPOSE_") or key in {
            "REDIS_URL",
            "CELERY_BROKER_URL",
            "CELERY_RESULT_BACKEND",
        }:
            monkeypatch.delenv(key)

    source = Path(__file__).resolve().parents[3] / "docker-compose.yml"
    shutil.copyfile(source, tmp_path / "compose.yml")
    (tmp_path / ".env").touch()
    command = ["docker", "compose", "-p", "float-config-test"]
    version = subprocess.run([*command, "version"], cwd=tmp_path, capture_output=True)
    if version.returncode:
        pytest.skip("Docker Compose CLI is unavailable")

    def render(*options):
        result = subprocess.run(
            [*command, *options, "config", "--format", "json"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)["services"]

    return render


def test_default_services_share_durable_stores_and_queue(render_compose):
    services = render_compose()
    assert "db" not in services
    for name in ("backend", "worker"):
        service = services[name]
        volumes = {
            mount["target"]: mount["source"]
            for mount in service["volumes"]
            if mount["type"] == "volume"
        }
        assert volumes["/app/data"] == "float-data"
        assert volumes["/app/blobs"] == "float-blobs"
        assert service["environment"]["CELERY_BROKER_URL"] == "redis://redis:6379/0"
        assert service["environment"]["CELERY_RESULT_BACKEND"] == "redis://redis:6379/0"
        assert "db" not in service["depends_on"]


def test_custom_queues_and_existing_postgres_volume(render_compose, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379/3")
    services = render_compose("--profile", "postgres")
    assert any(m["source"] == "db-data" for m in services["db"]["volumes"])
    for name in ("backend", "worker"):
        env = services[name]["environment"]
        assert env["CELERY_BROKER_URL"] == "redis://cache:6379/3"
        assert env["CELERY_RESULT_BACKEND"] == "redis://cache:6379/3"

    monkeypatch.setenv("CELERY_BROKER_URL", "redis://queue:6379/4")
    monkeypatch.setenv("CELERY_RESULT_BACKEND", "redis://results:6379/5")
    services = render_compose()
    for name in ("backend", "worker"):
        env = services[name]["environment"]
        assert env["CELERY_BROKER_URL"] == "redis://queue:6379/4"
        assert env["CELERY_RESULT_BACKEND"] == "redis://results:6379/5"
