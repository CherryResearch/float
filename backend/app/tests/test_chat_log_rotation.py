import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from app.utils import chat_log


@pytest.fixture
def log(monkeypatch, tmp_path):
    path = tmp_path / "chat.log"
    monkeypatch.setattr(chat_log, "LOG_FILE", path)
    monkeypatch.setattr(chat_log, "_now_iso", lambda: "test")
    return path


def rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def test_rotates_at_encoded_byte_boundary_and_replaces_old_backup(log, monkeypatch):
    chat_log.log_event("turn", {"n": 0, "value": "🎈"})
    limit = 3 * log.stat().st_size
    monkeypatch.setattr(chat_log, "MAX_LOG_BYTES", limit)
    for i in range(1, 10):
        chat_log.log_event("turn", {"n": i, "value": "🎈"})
    archive = log.with_name("chat.log.1")
    assert [r["n"] for r in rows(archive)] == [6, 7, 8]
    assert [r["n"] for r in rows(log)] == [9]
    assert archive.stat().st_size == limit
    assert log.stat().st_size < limit
    assert not log.with_name("chat.log.2").exists()


def test_single_oversized_record_becomes_small_correlated_marker(log):
    chat_log.log_event(
        "tool_event", {"message_id": "m", "result": {"sample": "猫" * 4000}}
    )
    assert rows(log) == [
        {
            "time": "test",
            "event": "tool_event",
            "message_id": "m",
            "details_omitted": "record_too_large",
        }
    ]
    assert log.stat().st_size < chat_log.MAX_RECORD_BYTES
    assert "sample" not in log.read_text(encoding="utf-8")


def test_deep_large_strings_and_wide_arrays_are_not_serialized(log, monkeypatch):
    original = json.JSONEncoder.iterencode

    def guarded(self, row, *args, **kwargs):
        assert "result" not in row, "an oversized value reached the encoder"
        return original(self, row, *args, **kwargs)

    monkeypatch.setattr(json.JSONEncoder, "iterencode", guarded)
    for value in ("x" * 1_000_000, [0] * 25000):
        chat_log.log_event("tool_event", {"result": [{"nested": value}]})
    assert [r["details_omitted"] for r in rows(log)] == ["record_too_large"] * 2


@pytest.mark.parametrize("filename", ["chat.log", "chat.log.1"])
def test_trims_preexisting_oversized_file_to_whole_recent_lines(
    log, monkeypatch, filename
):
    limit = 256
    monkeypatch.setattr(chat_log, "MAX_LOG_BYTES", limit)
    old = log.with_name(filename)
    prefix = json.dumps({"event": "old", "value": "🥝" * 500}, ensure_ascii=False)
    old.write_bytes((prefix + '\n{"event":"recent"}\n{"incomplete":"').encode("utf-8"))
    unrelated = log.with_name("other.log")
    unrelated.write_bytes(b"unrelated")
    chat_log.log_event("next")
    all_rows = (
        rows(log.with_name("chat.log.1"))
        if log.with_name("chat.log.1").exists()
        else []
    ) + rows(log)
    assert [r["event"] for r in all_rows] == ["recent", "next"]
    assert old.stat().st_size <= limit and log.stat().st_size <= limit
    assert unrelated.read_bytes() == b"unrelated"


def test_concurrent_worker_processes_and_threads_keep_complete_rows(log):
    script = """
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from app.utils import chat_log as log
log.LOG_FILE = Path(sys.argv[1])
log._now_iso = lambda: "test"
log.MAX_LOG_BYTES = 40 * len(log._record_bytes({"event":"turn","time":"test","id":"00"}))
def write(number):
    log.log_event("turn", {"id": f"{number:02}"})
start = int(sys.argv[2])
with ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(write, range(start, start+40)))
"""
    env = dict(os.environ, PYTHONPATH=str(Path(chat_log.__file__).resolve().parents[2]))

    def write(start):
        subprocess.run(
            [sys.executable, "-B", "-c", script, str(log), str(start)],
            check=True,
            env=env,
            timeout=30,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, [0, 40]))
    archive = log.with_name("chat.log.1")
    previous, current = rows(archive), rows(log)
    assert len(previous) == len(current) == 40
    assert {int(r["id"]) for r in previous + current} == set(range(80))
