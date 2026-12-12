"""Check launcher wiring with disposable state and no real service processes."""

import importlib.util
import json
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def log_context():
    """Launcher tests do not need backend session-data fixtures."""
    yield


@pytest.fixture
def launcher(monkeypatch):
    path = Path(__file__).resolve().parents[3] / "main.py"
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("terminal_launcher_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "flags, plain, pinned",
    [
        ([], False, True),
        (["--plain"], True, True),
        (["--no-pinned-header"], False, False),
        (["--plain", "--no-pinned-header"], True, False),
    ],
)
def test_terminal_cli_flags_configure_console(
    launcher, monkeypatch, flags, plain, pinned
):
    factory = MagicMock()
    run = MagicMock()
    monkeypatch.setattr(launcher, "LauncherConsole", factory)
    monkeypatch.setattr(launcher, "_run", run)
    monkeypatch.setattr(sys, "argv", ["float", *flags])

    launcher.main()

    factory.assert_called_once_with(plain=plain, pinned=pinned)
    assert run.call_args.args[1] is factory.return_value.__enter__.return_value
    factory.return_value.__exit__.assert_called_once()


@pytest.fixture
def runtime(launcher, monkeypatch, tmp_path):
    # Redirect every launcher-owned file to this test's temporary repository.
    monkeypatch.setattr(launcher, "__file__", str(tmp_path / "main.py"))
    vite = tmp_path / "frontend" / "node_modules" / ".bin" / "vite"
    vite.parent.mkdir(parents=True)
    vite.touch()
    monkeypatch.setenv("FLOAT_DEV_MODE", "false")
    monkeypatch.setattr(launcher, "_python_module_available", lambda _: True)
    monkeypatch.setattr(launcher.shutil, "which", lambda _: "npm.cmd")

    threads = []

    def fake_thread(**kwargs):
        threads.append(kwargs)
        return MagicMock()

    monkeypatch.setattr(
        launcher,
        "threading",
        SimpleNamespace(Lock=threading.Lock, Event=threading.Event, Thread=fake_thread),
    )
    monkeypatch.setattr(
        launcher,
        "signal",
        SimpleNamespace(
            SIGINT=signal.SIGINT, SIGTERM=signal.SIGTERM, signal=MagicMock()
        ),
    )

    def interrupt(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        launcher, "time", SimpleNamespace(time=time.time, sleep=interrupt)
    )
    events = []
    processes = {}
    console = MagicMock()
    console.__enter__.return_value = console
    console.close.side_effect = lambda: events.append("close")
    console.__exit__.side_effect = lambda *_: console.close()
    console.drain.side_effect = lambda proc: events.append(f"drain:{proc.source}")

    def popen(command, *, source, **kwargs):
        proc = MagicMock(pid=100 + len(processes), source=source)
        proc.poll.return_value = None
        proc.wait.side_effect = lambda: proc.poll.return_value

        def terminate():
            events.append(f"terminate:{source}")
            proc.poll.return_value = -15

        proc.terminate.side_effect = terminate
        processes[source] = proc
        return proc

    console.popen.side_effect = popen
    monkeypatch.setattr(launcher, "LauncherConsole", MagicMock(return_value=console))

    def run(*flags, expected_exit=0, background_defaults=False):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "float",
                "--no-open",
                *([] if background_defaults else ["--no-worker", "--no-redis"]),
                "--backend-host",
                "127.0.0.1",
                "--backend-port",
                "8123",
                "--frontend-port",
                "5178",
                *flags,
            ],
        )
        with pytest.raises(SystemExit) as exc:
            launcher.main()
        assert exc.value.code == expected_exit

    return SimpleNamespace(
        launcher=launcher,
        console=console,
        processes=processes,
        threads=threads,
        events=events,
        run=run,
        state_path=tmp_path / ".dev_state.json",
    )


@pytest.mark.parametrize(
    "flags, ui_url, api_url, dev",
    [
        ([], "http://localhost:5178", "http://127.0.0.1:8123", False),
        (["--server"], None, "http://127.0.0.1:8123", False),
        (["--ui"], "http://localhost:5178", None, False),
        (
            ["--backend-host", "::", "--dev"],
            "http://localhost:5178",
            "http://[::1]:8123",
            True,
        ),
    ],
)
def test_header_matches_selected_ports_and_enabled_services(
    runtime, flags, ui_url, api_url, dev
):
    runtime.run(*flags)

    runtime.console.set_endpoints.assert_called_with(
        ui_url=ui_url, api_url=api_url, dev=dev
    )
    expected_services = set()
    if ui_url:
        expected_services.add("frontend")
    if api_url:
        expected_services.add("backend")
    assert set(runtime.processes) == expected_services
    state = json.loads(runtime.state_path.read_text(encoding="utf-8"))
    assert state["launcher_running"] is False
    assert set(state["processes"]) == expected_services


def test_frontend_keeps_selected_port_and_cannot_clear_header(runtime):
    runtime.run("--ui")

    call = runtime.console.popen.call_args
    assert call.kwargs["source"] == "frontend"
    assert call.args[0] == [
        "npm.cmd",
        "run",
        "dev",
        "--",
        "--strictPort",
        "--clearScreen",
        "false",
    ]
    assert call.kwargs["env"]["VITE_PORT"] == "5178"
    runtime.console.run.assert_not_called()


def test_missing_npm_removes_frontend_link(runtime, monkeypatch):
    monkeypatch.setattr(runtime.launcher.shutil, "which", lambda _: None)

    runtime.run()

    runtime.console.set_endpoints.assert_called_with(
        ui_url=None, api_url="http://127.0.0.1:8123", dev=False
    )
    assert set(runtime.processes) == {"backend"}


@pytest.mark.parametrize(
    "flags, diagnostic",
    [
        ([], True),
        (["--with-worker"], False),
        (["--with-redis"], False),
        (["--agents"], False),
    ],
)
def test_automatic_background_fallback_is_status_only_but_explicit_failure_is_visible(
    runtime, monkeypatch, flags, diagnostic
):
    compose = MagicMock(return_value=False)
    monkeypatch.setattr(runtime.launcher, "_run_compose_service", compose)
    monkeypatch.setattr(runtime.launcher, "_can_connect", lambda *args, **kwargs: False)
    monkeypatch.setattr(runtime.launcher, "_broker_reachable", lambda _: False)
    runtime.run(*flags, background_defaults=True)
    assert compose.call_args.kwargs["diagnostic"] is diagnostic
    warnings = [
        call
        for call in runtime.console.log.call_args_list
        if "Could not start Redis" in call.args[0]
        or "Skipping worker startup" in call.args[0]
    ]
    assert len(warnings) == 2
    assert all(call.kwargs["diagnostic"] is diagnostic for call in warnings)
    runtime.console.set_jobs_status.assert_called_with("offline")


def test_startup_failure_terminates_started_service_and_restores_terminal(runtime):
    popen = runtime.console.popen.side_effect

    def fail_frontend(command, *, source, **kwargs):
        # Interrupt handlers must already exist while services are starting.
        assert runtime.launcher.signal.signal.call_count == 2
        if source == "frontend":
            raise RuntimeError("frontend launch failed")
        return popen(command, source=source, **kwargs)

    runtime.console.popen.side_effect = fail_frontend

    with pytest.raises(RuntimeError, match="frontend launch failed"):
        runtime.run()

    runtime.processes["backend"].terminate.assert_called_once()
    assert runtime.events == ["terminate:backend", "close"]


def test_monitor_restores_terminal_before_emergency_exit(runtime, monkeypatch):
    def exit_process(code):
        runtime.events.append(f"exit:{code}")
        raise SystemExit(code)

    def frontend_exits(_):
        proc = runtime.processes["frontend"]
        proc.poll.return_value = 7
        monitor = next(
            thread
            for thread in runtime.threads
            if thread.get("args", (None,))[0] == "frontend"
        )
        monitor["target"](*monitor["args"])

    monkeypatch.setattr(runtime.launcher.os, "_exit", exit_process)
    monkeypatch.setattr(runtime.launcher.time, "sleep", frontend_exits)

    runtime.run(expected_exit=7)

    assert runtime.events[:4] == [
        "drain:frontend",
        "terminate:backend",
        "close",
        "exit:7",
    ]
    runtime.processes["backend"].terminate.assert_called_once()
