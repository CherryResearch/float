"""Exercise launcher terminal ownership without starting Float services."""

import importlib.util
import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ANSI_PATTERN = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[78]"
)


class TerminalStream(io.StringIO):
    def isatty(self):
        return True


def test_live_runtime_rows_distinguish_engine_from_model_and_filter_control_text(
    console_module, monkeypatch
):
    import json
    from io import BytesIO

    selection = {
        "engine": "Local Maya",
        "model": "inkling-2-mini",
        "maya_candidate": True,
    }
    metadata = {
        "supported": True,
        "loaded": True,
        "status": "ok",
        "model": "inkling-2-mini",
        "context_length": 32768,
        "defaults": {"temperature": 0, "reasoning_effort": "high"},
        "resources": {
            "gpu": [{"used_bytes": 3 * 2**30, "total_bytes": 12 * 2**30}]
        },
    }
    calls = []

    class Backend:
        def open(self, url, timeout):
            calls.append(url)
            return BytesIO(
                json.dumps(
                    metadata if url.endswith("/maya/status") else selection
                ).encode()
            )

    monkeypatch.setattr(console_module, "build_opener", lambda *_: Backend())
    rows = console_module._runtime_rows("http://127.0.0.1:64494")
    assert rows[0].startswith("float  ")
    assert "Maya  |  loaded" in rows[1] and "VRAM 3.0/12.0" in rows[1]
    assert "inkling-2-mini" in rows[2]
    assert "32768" in rows[3] and "temp 0" in rows[3]
    metadata["model_label"] = "Inkling 2 Mini · UD-IQ3_XXS"
    rows = console_module._runtime_rows("http://127.0.0.1:64494")
    assert "Inkling 2 Mini · UD-IQ3_XXS" in rows[2]
    assert "requested" not in rows[2]
    selection["model"] = "other-model"
    rows = console_module._runtime_rows("http://127.0.0.1:64494")
    assert "requested other-model" in rows[2]
    calls.clear()
    selection.update(engine="Custom\x1b[2Jserver", model="other", maya_candidate=False)
    rows = console_module._runtime_rows("http://127.0.0.1:64494")
    assert "Customserver" in rows[1] and "\x1b" not in rows[1]
    assert rows[2].endswith("other") and len(calls) == 1


@pytest.fixture(autouse=True)
def log_context():
    """These subprocess tests do not use the backend or conversation fixtures."""
    yield


@pytest.fixture
def console_module(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "launcher_console.py"
    spec = importlib.util.spec_from_file_location("launcher_console_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def terminal(console_module, monkeypatch):
    stream = TerminalStream()
    dimensions = [os.terminal_size((100, 30))]
    restored = []
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(
        console_module, "_enable_vt", lambda _: lambda: restored.append(1)
    )
    monkeypatch.setattr(console_module, "_terminal_size", lambda _: dimensions[0])
    monkeypatch.setattr(
        console_module, "_host_memory", lambda: (32 * 1024**3, 64 * 1024**3)
    )
    return stream, dimensions, restored


def set_endpoints(console):
    console.set_endpoints(
        ui_url="http://localhost:5173",
        api_url="http://127.0.0.1:8000",
        dev=False,
    )


@pytest.mark.parametrize("plain", [False, True])
def test_redirected_output_has_readable_links_without_escape_codes(
    console_module, plain
):
    stream = io.StringIO()
    with console_module.LauncherConsole(stream=stream, plain=plain) as console:
        set_endpoints(console)
        console.log("[INFO] Launcher ready")

    output = stream.getvalue()
    assert "http://localhost:5173" in output
    assert "http://127.0.0.1:8000" in output
    assert "Launcher ready" in output
    assert "float / local workspace" in output
    assert "FLOAT" not in output
    assert "\x1b" not in output


def test_plain_mode_disables_terminal_controls_even_on_tty(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream, plain=True) as console:
        set_endpoints(console)
        console.log("A readable launch")

    assert "\x1b" not in stream.getvalue()
    assert "http://localhost:5173" in stream.getvalue()


def test_redirected_logs_remove_child_terminal_controls(console_module):
    stream = io.StringIO()
    with console_module.LauncherConsole(stream=stream) as console:
        console.log("\x1b[31mred warning\x1b[0m\x1b[2J", source="worker")

    assert "red warning" in stream.getvalue()
    assert "\x1b" not in stream.getvalue()


def test_unsupported_interactive_terminal_keeps_quiet_output(
    console_module, terminal, monkeypatch
):
    stream, _, _ = terminal
    monkeypatch.setattr(console_module, "_enable_vt", lambda _: None)
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Ordinary startup output", source="backend")
        console.log("WARNING: Fallback warning", source="backend")
        console.log(access_line(), source="backend")

    assert "Fallback warning" in stream.getvalue()
    assert "Ordinary startup output" not in stream.getvalue()
    assert access_line() not in stream.getvalue()
    assert "http://localhost:5173" in stream.getvalue()
    assert "\x1b" not in stream.getvalue()


def test_header_reserves_ten_rows_and_restores_terminal(console_module, terminal):
    stream, _, restored = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Server running", source="backend")
        active_output = stream.getvalue()
        assert "\x1b[11;30r" in active_output
        assert "http://localhost:5173" in active_output
        assert "http://127.0.0.1:8000" in active_output

    closed_output = stream.getvalue()[len(active_output) :]
    assert "\x1b[r" in closed_output
    assert "\x1b[0m" in closed_output
    assert restored == [1]
    console.close()
    assert restored == [1]


def test_tty_header_has_coloured_ascii_logo_and_clickable_links(
    console_module, terminal
):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        output = stream.getvalue()

    assert console_module._LOGO[0].rstrip() in output
    assert re.search(r"\x1b\[(?:\d+;)*(?:3[0-7]|9[0-7])m", output)
    assert "\x1b]8;;http://localhost:5173\x1b\\" in output
    assert "\x1b]8;;http://127.0.0.1:8000\x1b\\" in output
    assert output.count("\x1b]8;;\x1b\\") == 2


def test_no_color_keeps_pinned_header_without_colours_or_hyperlinks(
    console_module, terminal, monkeypatch
):
    stream, _, _ = terminal
    monkeypatch.setenv("NO_COLOR", "1")
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("WARNING: test warning", source="backend")
        output = stream.getvalue()

    assert "\x1b[11;30r" in output
    assert "http://localhost:5173" in output
    assert "http://127.0.0.1:8000" in output
    assert "[WARNING] test warning" in output
    assert not re.search(r"\x1b\[[0-9;]*m", output)
    assert "\x1b]8;" not in output


def test_lowercase_wordmark_preserves_info_alignment_and_status_copy(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        details = [
            "float Cherry",
            "Engine Maya",
            "Model inkling-2-mini",
            "Context 32768",
        ]
        console._runtime_rows = details
        rows = [ANSI_PATTERN.sub("", row) for row in console._header(120)]
        assert len(console_module._LOGO) == 5
        assert all(row.isascii() and len(row) == 28 for row in console_module._LOGO)
        assert len(rows) == 10
        assert all(row.index(detail) == 31 for row, detail in zip(rows[:4], details))
        assert rows[4].index("OPEN") == 31
        assert rows[4].index("http://localhost:5173") > 31
        assert rows[5].index("API") == 31
        compact = [ANSI_PATTERN.sub("", row) for row in console._header(80)]
        assert compact[0] == "float Cherry"
        assert len(compact) == 10 and compact[4].startswith("  OPEN")
        console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
        console.log(access_line(), source="backend")
        console.log("[INFO] Received signal, shutting down services...")
        events = ANSI_PATTERN.sub("", "\n".join(console._history))
        assert "float is ready" in events and "Stopping float." in events
        assert "Float" not in events and "FLOAT" not in events


def test_taller_ascenders_keep_small_letter_height_and_the_existing_baseline(
    console_module,
):
    previous_lower_rows = (
        r"  / _| | ___   __ _| |_",
        r" |  _| |/ _ \ / _` | __|",
        r" |_| |_|\___/ \__,_|\__|",
    )
    logo = console_module._LOGO
    assert len(logo) == 5
    # o/a retain their original three rows; only f/l/t occupy the ascender rows.
    assert all(not row[8:19].strip() for row in logo[:2])
    assert [row[8:19] for row in logo[-3:]] == [
        row[8:19] for row in previous_lower_rows
    ]
    assert logo[1][5:8] == "| |" and logo[1][19:22] == "| |"
    assert [row.rstrip() for row in logo[-2:]] == list(previous_lower_rows[-2:])


def test_taller_art_and_compact_views_share_the_same_scroll_start_on_resize(
    console_module, terminal
):
    stream, dimensions, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console._runtime_rows = [
            "float Cherry",
            "Engine Maya",
            "Model inkling",
            "Context 32768",
        ]
        for columns in (100, 80, 40, 100):
            before = len(stream.getvalue())
            dimensions[0] = os.terminal_size((columns, 24))
            console.refresh()
            assert "\x1b[11;24r" in stream.getvalue()[before:]
            rows = [ANSI_PATTERN.sub("", row) for row in console._header(columns)]
            assert len(rows) == 10
            assert all(len(row) < columns for row in rows)
            assert sum("OPEN" in row for row in rows) == 1
            assert rows[4].index("OPEN") == (31 if columns >= 92 else 2)
            assert rows[5].index("API") == rows[4].index("OPEN")


def test_context_failure_restores_terminal(console_module, terminal):
    stream, _, restored = terminal
    with pytest.raises(RuntimeError, match="startup failed"):
        with console_module.LauncherConsole(stream=stream) as console:
            set_endpoints(console)
            raise RuntimeError("startup failed")

    assert "\x1b[r" in stream.getvalue()
    assert restored == [1]


def test_resize_reestablishes_scroll_region(console_module, terminal):
    stream, dimensions, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        previous = len(stream.getvalue())
        dimensions[0] = os.terminal_size((72, 22))
        console.refresh()
        assert "\x1b[11;22r" in stream.getvalue()[previous:]


@pytest.mark.parametrize("rows", [7, 22])
def test_resize_retains_recent_service_output(console_module, terminal, rows):
    stream, dimensions, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        for number in range(40):
            console.log(f"WARNING: diagnostic-{number:02d}", source="backend")
        previous = len(stream.getvalue())
        dimensions[0] = os.terminal_size((72, rows))
        console.refresh()
        output = stream.getvalue()[previous:]

    assert "diagnostic-38" in output
    assert "diagnostic-39" in output
    assert output.index("diagnostic-38") < output.index("diagnostic-39")
    assert "diagnostic-00" not in output


@pytest.mark.parametrize("dimensions_value", [(80, 7), (30, 24)])
def test_small_terminal_keeps_events_quiet_without_invalid_region(
    console_module, terminal, dimensions_value
):
    stream, dimensions, _ = terminal
    dimensions[0] = os.terminal_size(dimensions_value)
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Small terminal normal output", source="backend")
        console.log("WARNING: Small terminal still works")
        console.log(access_line(), source="backend")

    output = stream.getvalue()
    assert "Small terminal still works" in output
    assert "Small terminal normal output" not in output
    assert access_line() not in output
    assert not re.search(r"\x1b\[\d+;\d+r", output)


def test_unpinned_tty_uses_banner_without_scroll_region(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream, pinned=False) as console:
        set_endpoints(console)
        console.log("Normal scrolling")

    output = stream.getvalue()
    assert "http://localhost:5173" in output
    assert "Normal scrolling" in output
    assert not re.search(r"\x1b\[\d+;\d+r", output)


@pytest.mark.parametrize("columns", [40, 45, 80, 100])
def test_header_does_not_wrap_into_log_rows(console_module, terminal, columns):
    stream, dimensions, _ = terminal
    dimensions[0] = os.terminal_size((columns, 24))
    with console_module.LauncherConsole(stream=stream) as console:
        console.set_endpoints(
            ui_url="http://[2001:db8:1234:5678:9abc:def0:1234:5678]:5173",
            api_url="http://[2001:db8:1234:5678:9abc:def0:1234:5678]:8000",
        )
        rendered = stream.getvalue()

    rows = re.split(r"\x1b\[\d*(?:;\d*)?[Hf]|\r|\n", rendered)
    visible_rows = [ANSI_PATTERN.sub("", row) for row in rows]
    assert any("FLOAT" in row.upper() for row in visible_rows)
    assert all(len(row) < columns for row in visible_rows), visible_rows


def test_child_cursor_controls_cannot_clear_or_replace_header(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        previous = len(stream.getvalue())
        console.log(
            "\x1b[2J\x1b[1;1H\x1b[?1049hWARNING: child message\x1b[0m",
            source="frontend",
        )
        output = stream.getvalue()[previous:]
        assert "child message" in output
        assert "\x1b[2J" not in output
        assert "\x1b[?1049h" not in output
        assert "\x1b[1;1H" not in output


def access_line(path="/api/health", code=200, method="GET"):
    return f'INFO:     127.0.0.1:51234 - "{method} {path} HTTP/1.1" {code} response'


def test_successful_pings_update_fixed_rows_without_scrolling(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        previous = len(stream.getvalue())
        for _ in range(12):
            console.log(access_line(), source="backend")
        console.log(access_line("/api/llm/provider/status"), source="backend")
        output = stream.getvalue()[previous:]

        assert not console._history
        assert '"GET ' not in output
        assert "\n" not in output
        assert "\x1b[7;1H" in output
        assert "\x1b[8;1H" in output
        assert "HTTP 200 | 12 checks" in output
        assert "HTTP 200 | 1 check" in output
        assert re.search(r"\d{2}:\d{2}:\d{2}", output)


def test_failed_status_stays_visible_until_that_endpoint_recovers(
    console_module, terminal
):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        failure = access_line("/api/llm/provider/status", 503)
        console.log(failure, source="backend")
        console.log(access_line("/api/rag/status"), source="backend")
        assert "HTTP 503 | 1 failing" in ANSI_PATTERN.sub(
            "", "\n".join(console._header(100))
        )
        assert "[ERROR] HTTP 503 /api/llm/provider/status" in ANSI_PATTERN.sub(
            "", stream.getvalue()
        )
        assert len(console._history) == 1

        console.log(access_line("/api/llm/provider/status"), source="backend")
        current = ANSI_PATTERN.sub("", "\n".join(console._header(100)))
        assert "HTTP 200 | 3 checks" in current
        assert "failing" not in current
        assert "503" not in current
        assert len(console._history) == 2
        assert "[RECOVERED] HTTP 200 /api/llm/provider/status" in console._history[-1]


def test_default_dashboard_suppresses_normal_service_output(console_module, terminal):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        for source, line in [
            ("float", "[INFO] Installing frontend dependencies..."),
            ("npm", "up to date, audited 468 packages in 1s"),
            ("npm", "143 packages are looking for funding"),
            ("frontend", "7:43:51 a.m. [vite] (client) hmr update /src/App.jsx"),
            ("backend", "INFO: Application startup complete."),
            ("backend", "08:43:19 | I | app.main | MemoryManager initialized."),
            (
                "backend",
                "08:43:19 | I | app.main | Backfill complete: {'failed': 0, 'error': None}",
            ),
            ("backend", '{"level":"INFO","message":"Backfill complete: failed=0"}'),
            ("frontend", "7:43:51 a.m. [vite] ws proxy error:"),
            ("backend", access_line("/api/chat", method="POST")),
            ("backend", access_line("/non-api-file")),
            ("worker", "Task received: routine background work"),
            ("backend", "normal unclassified service output"),
        ]:
            console.log(line, source=source)
        assert not console._history


def test_ready_event_waits_for_enabled_services_and_ignores_auxiliary_listener(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
        console.log("INFO: Uvicorn running on http://127.0.0.1:58486", source="backend")
        assert not console._history
        for _ in range(3):
            console.log(
                "INFO: Uvicorn running on http://0.0.0.0:8000", source="backend"
            )
            console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
            console.log(access_line(), source="backend")
        assert len(console._history) == 1
        assert "[READY] float is ready" in console._history[0]


def test_frontend_bootstrap_refusal_is_quiet_but_later_outage_is_visible(
    console_module, terminal, monkeypatch
):
    from contextlib import nullcontext

    clock = [0.0]
    monkeypatch.setattr(console_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        console_module.socket,
        "create_connection",
        lambda *args, **kwargs: nullcontext(),
    )
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        refusal = "Error: connect ECONNREFUSED 127.0.0.1:8000"
        console.log(refusal, source="frontend")
        console.log(refusal, source="frontend")
        assert not console._history
        console.log(refusal.replace(":8000", ":9000"), source="frontend")
        assert len(console._history) == 1
        console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
        console.log(access_line(), source="backend")
        assert "[READY]" in console._history[-1]
        clock[0] = 3.0
        console.log(refusal, source="frontend")
        assert "ECONNREFUSED 127.0.0.1:8000" in console._history[-1]
        assert len(console._history) == 3


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1"])
def test_late_startup_refusal_clears_only_after_reaching_the_refused_loopback_target(
    console_module, terminal, monkeypatch, peer
):
    from contextlib import nullcontext

    clock = [0.0]
    probes = []
    monkeypatch.setattr(console_module.time, "monotonic", lambda: clock[0])

    def reachable(target, timeout):
        probes.append((target, timeout))
        return nullcontext()

    monkeypatch.setattr(console_module.socket, "create_connection", reachable)
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
        console.log(access_line(), source="backend")
        clock[0] = 0.1
        for _ in range(4):
            console.log(f"Error: connect ECONNREFUSED {peer}:8000", source="frontend")
        assert len(console._history) == 1 and not probes
        clock[0] = 0.7
        console.refresh()
        assert probes == [((peer, 8000), 0.15)]
        assert console._pending_refusal is None
        assert len(console._history) == 1
        assert "ECONNREFUSED" not in terminal[0].getvalue()


@pytest.mark.parametrize(
    "first_refusal, expires, already_ready",
    [(0.1, 3.2, False), (0.1, 3.2, True), (11.5, 12.1, False)],
)
def test_persistent_startup_refusal_is_reported_once_with_a_bounded_delay(
    console_module, terminal, monkeypatch, first_refusal, expires, already_ready
):
    clock = [0.0]
    monkeypatch.setattr(console_module.time, "monotonic", lambda: clock[0])

    def unavailable(*args, **kwargs):
        raise ConnectionRefusedError("still unavailable")

    monkeypatch.setattr(console_module.socket, "create_connection", unavailable)
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        if already_ready:
            console.log("VITE v6.4.6 ready in 280 ms", source="frontend")
            console.log(access_line(), source="backend")
        initial_events = len(console._history)
        clock[0] = first_refusal
        refusal = "Error: connect ECONNREFUSED 127.0.0.1:8000"
        console.log(refusal, source="frontend")
        assert len(console._history) == initial_events
        clock[0] = expires
        console.refresh()
        assert len(console._history) == initial_events + 1
        assert "ECONNREFUSED" in console._history[-1]
        console.log(refusal, source="frontend")
        assert len(console._history) == initial_events + 1
        assert console._pending_refusal is None


@pytest.mark.parametrize("service", ["backend", "frontend"])
def test_single_service_launcher_has_one_ready_event(console_module, terminal, service):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        console.set_endpoints(
            api_url="http://127.0.0.1:8000" if service == "backend" else None,
            ui_url="http://localhost:5173" if service == "frontend" else None,
        )
        console.log(
            access_line() if service == "backend" else "VITE v6.4.6 ready in 280 ms",
            source=service,
        )
        assert len(console._history) == 1
        assert "[READY]" in console._history[0]


def test_http_error_deduplication_survives_duplicate_formats_and_resets_on_recovery(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        for _ in range(4):
            console.log(access_line("/api/health?token=private", 503), source="backend")
            console.log(
                "08:33:19 | E | GET /api/health?token=private -> 503 in 0.88 ms | 127.0.0.1",
                source="backend",
            )
        assert len(console._history) == 1
        console.log(access_line("/api/health", 200, "POST"), source="backend")
        assert len(console._history) == 1  # A different operation is not recovery.
        console.log(access_line(), source="backend")
        console.log(access_line(), source="backend")
        console.log(access_line(code=503), source="backend")
        assert len(console._history) == 3
        assert "RECOVERED" in console._history[1]
        assert "private" not in terminal[0].getvalue()


def test_warning_timestamp_and_traceback_details_do_not_repeat(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        for stamp in ("08:40:10", "08:40:20"):
            console.log(
                f"{stamp} | W | app.example | Disk nearly full", source="backend"
            )
            console.log(
                "Traceback (most recent call last):\n  File example.py, line 1\n    operation()\nCustomFault: unable to open model",
                source="backend",
            )
        assert len(console._history) == 2
        visible = ANSI_PATTERN.sub("", "\n".join(console._history))
        assert "[WARNING] app.example | Disk nearly full" in visible
        assert "[ERROR] CustomFault: unable to open model" in visible
        assert "File example.py" not in visible


@pytest.mark.parametrize("options", [{"plain": True}, {"pinned": False}])
def test_explicit_diagnostics_keep_raw_output_and_repeated_errors(
    console_module, terminal, options
):
    lines = [
        "up to date, audited 468 packages",
        "INFO: Application startup complete.",
        access_line(),
        "WARNING: retry needed",
        "Traceback (most recent call last):",
        "  File example.py, line 1",
        "CustomFault: failed",
    ]
    with console_module.LauncherConsole(stream=terminal[0], **options) as console:
        set_endpoints(console)
        for _ in range(2):
            console.log("\n".join(lines), source="backend")
        output = ANSI_PATTERN.sub("", terminal[0].getvalue())
        for line in lines:
            assert output.count(line) == 2


def test_term_dumb_keeps_interactive_output_quiet(console_module, monkeypatch):
    stream = TerminalStream()
    monkeypatch.setenv("TERM", "dumb")
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        for _ in range(4):
            console.log(access_line(), source="backend")
            console.log("INFO: service initialized", source="backend")
            console.log("ERROR: Connection refused", source="backend")
        assert len(console._history) == 1
    output = stream.getvalue()
    assert "\x1b" not in output
    assert '"GET' not in output and "service initialized" not in output
    assert output.count("Connection refused") == 1


@pytest.mark.parametrize(
    "options, visible",
    [({}, False), ({"plain": True}, True), ({"pinned": False}, True)],
)
def test_optional_job_diagnostics_do_not_leak_but_explicit_errors_do(
    console_module, terminal, options, visible
):
    with console_module.LauncherConsole(stream=terminal[0], **options) as console:
        set_endpoints(console)
        console.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('ERROR: optional Docker unavailable\\n')",
            ],
            source="redis",
            diagnostic=True,
        )
        console.log("WARNING: optional worker skipped", diagnostic=True)
        console.set_jobs_status("offline")
        console.log("ERROR: explicitly requested broker failed", source="redis")
        output = ANSI_PATTERN.sub("", terminal[0].getvalue())
        assert ("optional Docker unavailable" in output) is visible
        assert ("optional worker skipped" in output) is visible
        assert "explicitly requested broker failed" in output
        if not visible:
            assert "Jobs offline" in output


@pytest.mark.parametrize("columns", [40, 45, 66, 80, 100, 172])
def test_ram_and_vram_share_a_colored_row_at_all_dashboard_widths(
    console_module, terminal, columns
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        console._runtime_rows = [
            "float Cherry",
            "Engine   Maya  |  loaded  |  VRAM 10.5/12.0 GiB",
            "Model inkling-2-mini",
            "Context 32768",
        ]
        rows = console._header(columns)
        visible = [ANSI_PATTERN.sub("", row) for row in rows]
        assert len(rows) == 10
        assert "VRAM" in visible[8] and "RAM" in visible[8]
        assert "10.5/12.0" in visible[8] and "32.0/64" in visible[8]
        assert "VRAM" not in visible[1]
        assert "\x1b[30;105m" in rows[8] and "\x1b[30;106m" in rows[8]
        assert all(len(row) < columns for row in visible)


@pytest.mark.parametrize(
    "line, source, expected",
    [
        (
            access_line("/api/chat", 500, "POST"),
            "backend",
            "[ERROR] HTTP 500 /api/chat",
        ),
        (
            access_line("/api/health-extra", 404),
            "backend",
            "[ERROR] HTTP 404 /api/health-extra",
        ),
        (access_line(code=307), "backend", "[ERROR] HTTP 307 /api/health"),
        (
            access_line().replace("INFO:", "WARNING:"),
            "backend",
            "[WARNING] HTTP 200 /api/health",
        ),
        (
            "WARNING: health check timed out",
            "backend",
            "[WARNING] health check timed out",
        ),
        ("ERROR: health check failed", "backend", "[ERROR] health check failed"),
        (
            "[INFO] worker exited with code 7",
            "float",
            "[ERROR] worker exited with code 7",
        ),
    ],
)
def test_actionable_errors_and_warnings_are_summarized_once(
    console_module, terminal, line, source, expected
):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        for _ in range(3):
            console.log(line, source=source)
        assert expected in ANSI_PATTERN.sub("", stream.getvalue())
        assert len(console._history) == 1


@pytest.mark.parametrize("options", [{"plain": True}, {"pinned": False}, {}])
def test_unpinned_and_redirected_output_keep_successful_poll_lines(
    console_module, options
):
    stream = io.StringIO()
    with console_module.LauncherConsole(stream=stream, **options) as console:
        set_endpoints(console)
        console.log(access_line(), source="backend")
        console.log(access_line(), source="backend")
    assert stream.getvalue().count(access_line()) == 2
    assert "\x1b" not in stream.getvalue()


@pytest.mark.parametrize("columns", [40, 45, 80, 100])
def test_poll_status_rows_fit_terminal_and_do_not_include_queries(
    console_module, terminal, columns
):
    stream, dimensions, _ = terminal
    dimensions[0] = os.terminal_size((columns, 24))
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log(
            access_line("/api/llm/provider/status?url=private-value"),
            source="backend",
        )
        console.log(access_line(code=503), source="backend")
        rows = [ANSI_PATTERN.sub("", row) for row in console._header(columns)]
        assert all(len(row) < columns for row in rows)
        assert "HTTP 503" in rows[6]
        assert "HTTP 200" in rows[7]
        assert "private-value" not in stream.getvalue()


def test_poll_status_survives_resize_without_leaking_raw_pings(
    console_module, terminal
):
    stream, dimensions, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log(access_line(), source="backend")
        dimensions[0] = os.terminal_size((80, 12))
        console.log(access_line(), source="backend")
        assert not console._history
        assert access_line() not in ANSI_PATTERN.sub("", stream.getvalue())
        dimensions[0] = os.terminal_size((100, 30))
        previous = len(stream.getvalue())
        console.refresh()
        output = stream.getvalue()[previous:]
        assert "\x1b[11;30r" in output
        assert "HTTP 200 | 2 checks" in output


def test_poll_child_controls_do_not_leak_into_status_rows(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        previous = len(stream.getvalue())
        console.log("\x1b[2J\x1b[?1049h" + access_line() + "\x1b[0m", source="backend")
        output = stream.getvalue()[previous:]
        assert "HTTP 200" in output
        assert "\x1b[2J" not in output
        assert "\x1b[?1049h" not in output


def test_host_memory_refreshes_in_place_without_repainting_unchanged_rows(
    console_module, terminal, monkeypatch
):
    stream, _, _ = terminal
    samples = []
    clock = [0.0]

    def memory():
        samples.append(1)
        return (32 + len(samples)) * 1024**3, 64 * 1024**3

    monkeypatch.setattr(console_module, "_host_memory", memory)
    monkeypatch.setattr(console_module.time, "monotonic", lambda: clock[0])
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        previous = len(stream.getvalue())
        clock[0] = 1.0
        console.refresh()
        assert len(stream.getvalue()) == previous
        assert len(samples) == 1
        clock[0] = 2.0
        console.refresh()
        updated = stream.getvalue()[previous:]
        assert "\x1b[9;1H" in updated
        assert "System RAM 34.0/64.0 GiB (53%)" in updated
        assert "\n" not in updated
        assert "\x1b[1;1H" not in updated
        assert len(samples) == 2


def test_missing_host_memory_is_explicit(console_module, terminal, monkeypatch):
    stream, _, _ = terminal
    monkeypatch.setattr(console_module, "_host_memory", lambda: None)
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        assert "System RAM unavailable" in stream.getvalue()


def test_resource_poll_and_timing_duplicate_leave_scrollback_for_events(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        console.log(access_line("/api/agents/resources"), source="backend")
        timing = (
            "08:33:19 | I | GET /api/agents/resources -> 200 in 0.88 ms | 127.0.0.1"
        )
        console.log(timing, source="backend")
        assert not console._history
        assert console._poll_counts["STATUS"] == 1
        console.log(timing.replace("200 in", "503 in"), source="backend")
        console.log(timing.replace("GET", "POST"), source="backend")
        assert len(console._history) == 1


def test_unlisted_api_reads_and_routine_socket_events_do_not_scroll(
    console_module, terminal
):
    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        console.log(
            access_line("/api/new/dashboard/thing?key=private"), source="backend"
        )
        console.log(
            '{"logger":"float.access","level":"INFO","method":"GET","path":"/api/new/dashboard/thing","status_code":200}',
            source="backend",
        )
        console.log(
            "08:38:14 | I | app.routes | Thoughts websocket disconnected",
            source="backend",
        )
        console.log("INFO:     connection open", source="backend")
        assert not console._history
        assert console._other_reads == 1 and console._socket_events == 2
        console.log(
            access_line("/api/conversations/sess-123", method="POST"), source="backend"
        )
        console.log(
            "08:38:14 | I | POST /api/conversations/sess-123 -> 200 in 8.00 ms | 127.0.0.1",
            source="backend",
        )
        console.log(
            "08:38:15 | I | app.routes | notification SSE cancelled", source="backend"
        )
        assert (
            console._saves == 1 and console._socket_events == 3 and not console._history
        )
        assert "private" not in terminal[0].getvalue()
        console.log("ERROR: websocket failed", source="backend")
        assert len(console._history) == 1


def test_json_access_error_cannot_inject_terminal_controls(console_module, terminal):
    import json

    with console_module.LauncherConsole(stream=terminal[0]) as console:
        set_endpoints(console)
        previous = len(terminal[0].getvalue())
        console.log(
            json.dumps(
                {
                    "logger": "float.access",
                    "level": "ERROR",
                    "method": "GET",
                    "path": "/api/example\x1b[2J\nforged?token=private",
                    "status_code": 500,
                }
            ),
            source="backend",
        )
        output = terminal[0].getvalue()[previous:]
        assert "HTTP 500 /api/example forged" in ANSI_PATTERN.sub("", output)
        assert "\x1b[2J" not in output and "private" not in output
        assert len(console._history) == 1


def test_run_drains_stderr_and_final_output_without_newline(console_module):
    stream = io.StringIO()
    command = [
        sys.executable,
        "-c",
        "import sys; print('stdout marker'); "
        "sys.stderr.write('stderr marker\\n'); "
        "sys.stdout.write('last fragment'); sys.exit(3)",
    ]
    with console_module.LauncherConsole(stream=stream) as console:
        result = console.run(command, source="worker")
        output = stream.getvalue()

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 3
    assert "stdout marker" in output
    assert "stderr marker" in output
    assert "last fragment" in output


def test_popen_drains_finished_child_before_terminal_closes(console_module):
    stream = io.StringIO()
    with console_module.LauncherConsole(stream=stream) as console:
        process = console.popen(
            [sys.executable, "-c", "import sys; sys.stderr.write('final diagnostic')"],
            source="backend",
        )
        assert isinstance(process, subprocess.Popen)
        assert process.wait(timeout=10) == 0
        console.drain(process)
        assert "final diagnostic" in stream.getvalue()

    assert "final diagnostic" in stream.getvalue()
