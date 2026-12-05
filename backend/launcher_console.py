"""A small terminal dashboard for the launcher, without a UI dependency."""

import os
import re
import shutil
import subprocess
import sys
import threading
from collections import deque
from datetime import datetime

_ESC = "\x1b["
_RESET = f"{_ESC}0m"
_ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[()][0-2A-Z]|[@-Z\\-_])"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_LOGO = (
    r"  _____ _     ___   _ _____ ",
    r" |  ___| |   / _ \ / \_   _|",
    r" |  _| | |__| (_) / _ \| |  ",
    r" |_|   |_____\___/_/ \_\_|  ",
)


def _clean(text: str) -> str:
    # Children (notably Vite) must not clear or reposition the dashboard.
    return _CONTROL.sub("", _ANSI.sub("", text)).expandtabs(4)


def _terminal_size(stream) -> os.terminal_size:
    try:
        return os.get_terminal_size(stream.fileno())
    except (AttributeError, OSError, ValueError):
        return shutil.get_terminal_size((80, 24))


def _enable_vt(stream):
    """Return a console-mode restorer, or None when VT is unavailable."""
    if not stream.isatty() or os.environ.get("TERM") == "dumb":
        return None
    if os.name != "nt":
        return lambda: None
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetConsoleMode.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = wintypes.DWORD()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return None
        # ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING
        if not kernel.SetConsoleMode(handle, mode.value | 0x0001 | 0x0004):
            return None
        return lambda: kernel.SetConsoleMode(handle, mode.value)
    except (AttributeError, OSError, ValueError):
        return None


class LauncherConsole:
    """Keep seven header rows above serialized, scrolling service output."""

    def __init__(self, *, stream=None, plain=False, pinned=True):
        self.stream = stream if stream is not None else sys.stdout
        self.plain = plain
        self.want_pinned = pinned
        self._restore = None
        self._color = False
        self._pinned = False
        self._closed = False
        self._configured = False
        self._size = None
        self._lock = threading.RLock()
        self._readers = {}
        self._history = deque(maxlen=200)
        self._ui_url = None
        self._api_url = None
        self._dev = False

    def __enter__(self):
        if not self.plain:
            self._restore = _enable_vt(self.stream)
        self._color = self._restore is not None and "NO_COLOR" not in os.environ
        return self

    def __exit__(self, *_):
        self.close()

    def _write(self, text):
        self.stream.write(text)
        self.stream.flush()

    def _paint(self, text, code):
        return f"{_ESC}{code}m{text}{_RESET}" if self._color else text

    def _link(self, url, width):
        label = url if len(url) <= width else url[: max(0, width - 3)] + "..."
        label = self._paint(label, "1;96;4")
        if self._color:
            return f"\x1b]8;;{url}\x1b\\{label}\x1b]8;;\x1b\\"
        return label

    def _header(self, columns):
        width = max(1, columns - 1)
        details = (
            "FLOAT / LOCAL WORKSPACE",
            "Development / auto-reload" if self._dev else "Your space to think.",
            "Service output below",
            "Ctrl+C to stop",
        )
        if width >= 66:
            rows = [
                self._paint(art, color)
                + self._paint(("   " + detail)[: width - len(art)], "2")
                for art, detail, color in zip(
                    _LOGO, details, ("1;96", "1;36", "1;94", "1;95")
                )
            ]
        else:
            rows = [self._paint(detail[:width], "1;96") for detail in details]
        for label, url in (("OPEN", self._ui_url), ("API ", self._api_url)):
            prefix = f"  {label}  "
            value = self._link(url, width - len(prefix)) if url else "not started"
            rows.append(self._paint(prefix, "1;37") + value)
        rows.append(self._paint("  " + "-" * max(0, width - 2), "2;36"))
        return rows

    def set_endpoints(self, *, ui_url=None, api_url=None, dev=False):
        with self._lock:
            changed = (ui_url, api_url, dev) != (
                self._ui_url,
                self._api_url,
                self._dev,
            )
            first = not self._configured
            self._ui_url, self._api_url, self._dev = ui_url, api_url, dev
            self._configured = True
            self.refresh()
            if self._pinned:
                if changed and not first:
                    self._draw_header()
            elif first or changed:
                if self._restore and not self._closed and self._size.columns >= 40:
                    self._write("\n".join(self._header(self._size.columns)) + "\n")
                else:
                    self._write("\n  FLOAT / LOCAL WORKSPACE\n")
                    for label, url in (("OPEN", ui_url), ("API", api_url)):
                        if url:
                            self._write(f"  {label:4}  {url}\n")
                    self._write("  Ctrl+C to stop\n\n")

    def _draw_header(self):
        # Save/restore only while holding the same lock used for log writes.
        rows = self._header(self._size.columns)
        self._write(
            "\x1b7"
            + "".join(f"{_ESC}{i};1H{_ESC}2K{row}" for i, row in enumerate(rows, 1))
            + "\x1b8"
        )

    def refresh(self):
        with self._lock:
            if self._closed or not self._configured:
                return
            size = _terminal_size(self.stream)
            if size == self._size:
                return
            was_pinned = self._pinned
            self._size = size
            self._pinned = bool(
                self.want_pinned
                and self._restore
                and size.lines >= 12
                and size.columns >= 40
            )
            if self._pinned:
                # Keep the normal screen buffer: no alternate-screen log loss.
                self._write(f"{_ESC}r{_ESC}2J{_ESC}H{_ESC}8;{size.lines}r{_ESC}8;1H")
                self._draw_header()
                for line in list(self._history)[-(size.lines - 8) :]:
                    self._write(line + "\n")
            elif was_pinned:
                self._write(f"{_ESC}r{_ESC}2J{_ESC}H")
                for line in list(self._history)[-max(1, size.lines - 1) :]:
                    self._write(line + "\n")

    def log(self, message, *, source="float"):
        with self._lock:
            self.refresh()
            for line in _clean(str(message)).splitlines() or [""]:
                if self._restore and not self._closed:
                    color = {"backend": "36", "frontend": "35", "worker": "33"}.get(
                        source, "94"
                    )
                    prefix = self._paint(datetime.now().strftime("  %H:%M:%S"), "2")
                    prefix += self._paint(f"  {source:<8} | ", color)
                    if re.search(r"\b(ERROR|CRITICAL|Traceback)\b", line):
                        line = self._paint(line, "91")
                    elif re.search(r"\b(WARN|WARNING)\b", line):
                        line = self._paint(line, "93")
                    rendered = prefix + line
                else:
                    prefix = "" if source == "float" else f"[{source}] "
                    rendered = prefix + line
                self._history.append(rendered)
                self._write(rendered + "\n")

    def popen(self, command, *, source, **kwargs):
        env = dict(kwargs.pop("env", os.environ))
        env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            **kwargs,
        )

        def drain():
            with proc.stdout:
                for line in proc.stdout:
                    self.log(line.rstrip("\r\n"), source=source)

        reader = threading.Thread(target=drain, daemon=True)
        self._readers[proc.pid] = reader
        reader.start()
        return proc

    def drain(self, proc):
        reader = self._readers.pop(proc.pid, None)
        if reader:
            reader.join(timeout=1)

    def run(self, command, *, source, check=False, **kwargs):
        proc = self.popen(command, source=source, **kwargs)
        code = proc.wait()
        self.drain(proc)
        if check and code:
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._pinned:
                    self._write(f"{_ESC}r{_RESET}{_ESC}{self._size.lines};1H\n")
                elif self._restore:
                    self._write(_RESET)
            finally:
                self._pinned = False
                if self._restore:
                    self._restore()
