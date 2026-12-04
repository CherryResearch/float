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


def test_unsupported_terminal_falls_back_to_plain_output(
    console_module, terminal, monkeypatch
):
    stream, _, _ = terminal
    monkeypatch.setattr(console_module, "_enable_vt", lambda _: None)
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Fallback ready")

    assert "Fallback ready" in stream.getvalue()
    assert "http://localhost:5173" in stream.getvalue()
    assert "\x1b" not in stream.getvalue()


def test_header_reserves_seven_rows_and_restores_terminal(console_module, terminal):
    stream, _, restored = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Server running", source="backend")
        active_output = stream.getvalue()
        assert "\x1b[8;30r" in active_output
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

    assert "_____" in output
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

    assert "\x1b[8;30r" in output
    assert "http://localhost:5173" in output
    assert "http://127.0.0.1:8000" in output
    assert "WARNING: test warning" in output
    assert not re.search(r"\x1b\[[0-9;]*m", output)
    assert "\x1b]8;" not in output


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
        assert "\x1b[8;22r" in stream.getvalue()[previous:]


@pytest.mark.parametrize("rows", [7, 22])
def test_resize_retains_recent_service_output(console_module, terminal, rows):
    stream, dimensions, _ = terminal
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        for number in range(40):
            console.log(f"diagnostic-{number:02d}", source="backend")
        previous = len(stream.getvalue())
        dimensions[0] = os.terminal_size((72, rows))
        console.refresh()
        output = stream.getvalue()[previous:]

    assert "diagnostic-38" in output
    assert "diagnostic-39" in output
    assert output.index("diagnostic-38") < output.index("diagnostic-39")
    assert "diagnostic-00" not in output


def test_short_terminal_keeps_logs_visible_without_invalid_region(
    console_module, terminal
):
    stream, dimensions, _ = terminal
    dimensions[0] = os.terminal_size((80, 7))
    with console_module.LauncherConsole(stream=stream) as console:
        set_endpoints(console)
        console.log("Small terminal still works")

    output = stream.getvalue()
    assert "Small terminal still works" in output
    assert not re.search(r"\x1b\[8;\d+r", output)


def test_unpinned_tty_uses_banner_without_scroll_region(console_module, terminal):
    stream, _, _ = terminal
    with console_module.LauncherConsole(stream=stream, pinned=False) as console:
        set_endpoints(console)
        console.log("Normal scrolling")

    output = stream.getvalue()
    assert "http://localhost:5173" in output
    assert "Normal scrolling" in output
    assert not re.search(r"\x1b\[8;\d+r", output)


@pytest.mark.parametrize("columns", [40, 45, 80])
def test_header_does_not_wrap_into_log_rows(console_module, terminal, columns):
    stream, dimensions, _ = terminal
    dimensions[0] = os.terminal_size((columns, 24))
    with console_module.LauncherConsole(stream=stream) as console:
        console.set_endpoints(
            ui_url="http://localhost:5173",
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
            "\x1b[2J\x1b[1;1H\x1b[?1049hchild message\x1b[0m",
            source="frontend",
        )
        output = stream.getvalue()[previous:]
        assert "child message" in output
        assert "\x1b[2J" not in output
        assert "\x1b[?1049h" not in output
        assert "\x1b[1;1H" not in output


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
