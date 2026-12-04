import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from app.utils import memory_store
from app.utils.file_lock import file_lock


def test_cross_process_writer_merges_its_changes_under_the_lock(tmp_path):
    target = tmp_path / "memory.json"
    ready = tmp_path / "ready"
    memory_store.save({"initial": "original", "old": "remove"}, target)
    script = """
import sys
from pathlib import Path
from app.utils import memory_store
target, ready = map(Path, sys.argv[1:])
previous = memory_store.load(target)
ready.touch()
memory_store.save({"initial": "original", "mine": "new"}, target, previous=previous)
"""
    env = dict(
        os.environ, PYTHONPATH=str(Path(memory_store.__file__).resolve().parents[2])
    )
    with file_lock(tmp_path / ".memory.json.lock"):
        worker = subprocess.Popen(
            [sys.executable, "-B", "-c", script, str(target), str(ready)], env=env
        )
        try:
            deadline = time.monotonic() + 20
            while (
                not ready.is_file()
                and worker.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert ready.is_file() and worker.poll() is None
            target.write_text(
                json.dumps({"initial": "new wording", "old": "remove", "peer": "keep"}),
                encoding="utf-8",
            )
        except BaseException:
            worker.kill()
            worker.wait()
            raise
    try:
        assert worker.wait(timeout=20) == 0
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()
    assert memory_store.load(target) == {
        "initial": "new wording",
        "mine": "new",
        "peer": "keep",
    }


@pytest.mark.parametrize(
    "previous,edited,current",
    [
        ({"a": "old"}, {"a": "revision"}, {"a": "other"}),
        ({"a": "old"}, {}, {"a": "changed"}),
        ({}, {"a": "creation"}, {"a": "already created"}),
        ({"a": "old"}, {"a": "restore"}, {}),
        ({"a": False}, {"a": True}, {"a": 0}),
    ],
)
def test_conflict_rejects_complete_json_update(tmp_path, previous, edited, current):
    path = tmp_path / "notes.json"
    memory_store.save(current, path)
    with pytest.raises(memory_store.MemoryWriteConflict):
        memory_store.save({**edited, "another": "edit"}, path, previous=previous)
    assert memory_store.load(path) == current


def test_checked_json_save_preserves_unreadable_store_and_reports_failed_replace(
    tmp_path, monkeypatch
):
    path = tmp_path / "notes.json"
    path.write_text("[", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        memory_store.save({"new": "text"}, path, previous={})
    assert path.read_text(encoding="utf-8") == "["
    memory_store.save({"a": "old"}, path)

    def fail_replace(self, destination):
        raise PermissionError("write denied")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(PermissionError):
        memory_store.save({"a": "new"}, path, previous={"a": "old"})
    assert memory_store.load(path) == {"a": "old"}
    assert not list(tmp_path.glob("*.tmp"))


def test_calendar_still_locks_the_same_local_event(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOAT_CALENDAR_DIR", str(tmp_path))
    from app.utils import calendar_store

    monkeypatch.setattr(calendar_store, "EVENTS_DIR", tmp_path)
    calendar_store.save_event("sample", {"id": "sample"})
    calendar_store.update_event("sample", lambda old: {**old, "title": "Updated"})
    assert calendar_store.load_event("sample") == {"id": "sample", "title": "Updated"}
    assert (tmp_path / ".sample.json.lock").is_file()
