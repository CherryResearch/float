"""A small terminal dashboard for the launcher, without a UI dependency."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

_ESC = "\x1b["
_RESET = f"{_ESC}0m"
_ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"[()][0-2A-Z]|[@-Z\\-_])"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_ACCESS = re.compile(
    r'^INFO:\s+\S+\s+-\s+"(?P<method>GET|HEAD|POST) (?P<path>/\S*) '
    r'HTTP/\d(?:\.\d)?" (?P<code>[1-5]\d\d)(?:\s+[^\r\n]*)?$'
)
_REQUEST_TIMING = re.compile(
    r"^\d{2}:\d{2}:\d{2} \| I \| (?P<method>GET|HEAD|POST) (?P<path>/\S*) "
    r"-> (?P<code>[1-5]\d\d) in [\d.]+ ms \| \S+$"
)
_SOCKET = re.compile(
    r'(?:INFO:\s+(?:connection (?:open|closed)|\S+ - "WebSocket /[^"]*" \[accepted\])'
    r"|\d{2}:\d{2}:\d{2} \| I \| app\.routes \| (?:Thoughts websocket disconnected|notification SSE cancelled))"
)
_SESSION_SAVE = re.compile(r"/api/conversations/sess-[a-zA-Z0-9_-]+")
_HTTP_EVENT = re.compile(
    r'(?:^(?P<level>INFO|WARNING|ERROR):\s+\S+\s+-\s+"(?P<method>[A-Z]+) '
    r'(?P<path>/\S*) HTTP/\d(?:\.\d)?" (?P<code>[1-5]\d\d)(?:\s+[^\r\n]*)?$)'
)
_TIMING_EVENT = re.compile(
    r"^\d{2}:\d{2}:\d{2} \| (?P<level>[IWE]) \| (?P<method>[A-Z]+) (?P<path>/\S*) "
    r"-> (?P<code>[1-5]\d\d) in [\d.]+ ms \| \S+$"
)
_PROBLEM = re.compile(
    r"\b(?:\w*(?:error|exception)|critical|warn(?:ing)?|fatal|panic|failed|failure|unavailable)\b",
    re.IGNORECASE,
)
_POLL_PATHS = {
    "/health": "HEALTH",
    "/api/health": "HEALTH",
    "/api/llm/runtime/selection": "STATUS",
    "/api/llm/provider/status": "STATUS",
    "/api/llm/maya/status": "STATUS",
    "/api/llm/server/models": "STATUS",
    "/api/llm/provider/models": "STATUS",
    "/api/agents/resources": "STATUS",
    "/api/conversations": "STATUS",
    "/api/llm/local-status": "STATUS",
    "/api/mcp/status": "STATUS",
    "/api/celery/status": "STATUS",
    "/api/rag/status": "STATUS",
    "/api/weaviate/status": "STATUS",
    "/api/background/autonomy/status": "STATUS",
    "/api/attachments/caption/status": "STATUS",
}
_HEADER_ROWS = 10
_LOGO = tuple(
    row.ljust(28)
    for row in (
        r"   __ _             _",
        r"  / _| |           | |",
        r" | |_| | ___   __ _| |_",
        r" |  _| |/ _ \ / _` | __|",
        r" |_| |_|\___/ \__,_|\__|",
    )
)


def _clean(text: str) -> str:
    # Children (notably Vite) must not clear or reposition the dashboard.
    return _CONTROL.sub("", _ANSI.sub("", text)).expandtabs(4)


def _label(value):
    return " ".join(_clean(str(value or "")).split())[:160]


def _runtime_rows(api_url):
    # Only call the launcher's own backend. Never print arbitrary server URLs or keys.
    opener = build_opener(ProxyHandler({}))

    def read(path):
        with opener.open(api_url + path, timeout=4) as response:
            return json.loads(response.read(32768))

    host = socket.gethostname()
    try:
        addresses = list(dict.fromkeys(socket.gethostbyname_ex(host)[2]))
    except OSError:
        addresses = []
    host_info = "  ".join(["float", _label(host), *addresses])
    try:
        selection = read("/api/llm/runtime/selection")
        engine = _label(selection.get("engine")) or "unselected"
        model = _label(selection.get("model")) or "default"
        facts = [host_info, f"Engine   {engine}", f"Request  {model}", "Ctrl+C to stop"]
        if not selection.get("maya_candidate"):
            return facts
        maya = read("/api/llm/maya/status")
        if not maya.get("supported"):
            facts[3] = "Maya status unavailable"
            return facts
        status = _label(maya.get("status")) or "unknown"
        if status == "ok" and maya.get("loaded") is True:
            status = "loaded"
        facts[1] = f"Engine   Maya  |  {'busy' if maya.get('busy') else status}"
        cards = (maya.get("resources") or {}).get("gpu") or []
        if cards:
            used, total = cards[0].get("used_bytes"), cards[0].get("total_bytes")
            if (
                isinstance(used, (int, float))
                and isinstance(total, (int, float))
                and total > 0
            ):
                facts[1] += f"  |  VRAM {used / 2**30:.1f}/{total / 2**30:.1f} GiB"
        model_label = _label(maya.get("model_label")) or _label(maya.get("model"))
        facts[2] = f"Model    {model_label or 'unknown'}"
        if model != "default" and model != maya.get("model"):
            facts[2] += "  |  requested " + model
        defaults = maya.get("defaults") or {}
        ctx = maya.get("context_length") or "?"
        temp = defaults.get("temperature")
        effort = _label(defaults.get("reasoning_effort")) or "?"
        facts[
            3
        ] = f"Context {ctx}  |  defaults: temp {temp if temp is not None else '?'} / think {effort}"
        return facts
    except (OSError, TypeError, ValueError, AttributeError):
        return [host_info, "Runtime status unavailable", "", "Ctrl+C to stop"]


def _terminal_size(stream) -> os.terminal_size:
    try:
        return os.get_terminal_size(stream.fileno())
    except (AttributeError, OSError, ValueError):
        return shutil.get_terminal_size((80, 24))


def _host_memory():
    """Host physical RAM used/total, without an optional monitoring dependency."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD),
                ("load", wintypes.DWORD),
                *[
                    (name, ctypes.c_ulonglong)
                    for name in (
                        "total_phys",
                        "avail_phys",
                        "total_page",
                        "avail_page",
                        "total_virtual",
                        "avail_virtual",
                        "avail_extended",
                    )
                ],
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        query = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(MemoryStatus)]
        query.restype = wintypes.BOOL
        if query(ctypes.byref(status)) and status.total_phys:
            return status.total_phys - status.avail_phys, status.total_phys
    except (AttributeError, OSError, ValueError):
        pass
    return None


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
    """Keep endpoints and routine checks above scrolling service output."""

    def __init__(self, *, stream=None, plain=False, pinned=True):
        self.stream = stream if stream is not None else sys.stdout
        self.plain = plain
        self.want_pinned = pinned
        # Header rendering can fall back; interactive quiet mode should not.
        self._quiet = bool(not plain and pinned and self.stream.isatty())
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
        self._polls = {}
        self._poll_counts = {"HEALTH": 0, "STATUS": 0}
        self._other_reads = 0
        self._socket_events = 0
        self._saves = 0
        self._memory = None
        self._memory_due = 0.0
        self._drawn_rows = []
        self._runtime_rows = None
        self._sample_in_flight = False
        self._sample_due = 0.0
        self._ready_services = set()
        self._ready_announced = False
        self._notices = {}
        self._http_failures = {}
        self._tracebacks = set()
        self._jobs_status = None
        self._startup_at = None
        self._ready_at = None
        self._pending_refusal = None
        self._refusal_expired = False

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
        details = list(
            self._runtime_rows
            or (
                "float / local workspace",
                "Development / auto-reload" if self._dev else "Your space to think.",
                "Starting services...",
                "Ctrl+C to stop",
            )
        )
        # Keep model memory and host memory together, including on narrow terminals.
        details[1], _, vram = details[1].partition("  |  VRAM ")
        if width >= (91 if self._runtime_rows else 66):
            rows = [
                self._paint(art, color)
                + self._paint(("   " + detail)[: width - len(art)], "1")
                for art, detail, color in zip(
                    _LOGO[:4], details, ("1;96", "1;96", "1;36", "1;94")
                )
            ]
            # OPEN shares the fifth art row; compact and wide headers stay ten rows.
            prefix = "   OPEN  "
            available = width - len(_LOGO[-1]) - len(prefix)
            value = (
                self._link(self._ui_url, available) if self._ui_url else "not started"
            )
            rows.append(
                self._paint(_LOGO[-1], "1;95") + self._paint(prefix, "1;37") + value
            )
            endpoints = (("API ", self._api_url),)
            endpoint_indent = len(_LOGO[-1]) + 3
        else:
            rows = [self._paint(detail[:width], "1;96") for detail in details]
            endpoints = (("OPEN", self._ui_url), ("API ", self._api_url))
            endpoint_indent = 2
        for label, url in endpoints:
            prefix = " " * endpoint_indent + f"{label}  "
            value = self._link(url, width - len(prefix)) if url else "not started"
            rows.append(self._paint(prefix, "1;37") + value)
        for label in ("HEALTH", "STATUS"):
            text, failed = self._poll_summary(label, width)
            rows.append(self._paint(text[:width], "30;103" if failed else "1;96"))
        memory = "System RAM unavailable" if width >= 66 else "RAM n/a"
        if self._memory is not None:
            used, total = (value / 1024**3 for value in self._memory)
            memory = (
                f"System RAM {used:.1f}/{total:.1f} GiB ({used/total:.0%})"
                if width >= 66
                else f"RAM {used:.1f}/{total:.0f}G"
            )
        gpu = f"VRAM {vram or 'unavailable'}"
        if width < 66:
            gpu = f"VRAM {vram.replace(' GiB', 'G') if vram else 'n/a'}"
        resources = [("  " + gpu + "  ", "30;105"), ("  " + memory + "  ", "30;106")]
        resource_row = ""
        remaining = width
        for text, color in resources:
            resource_row += self._paint(text[:remaining], color)
            remaining = max(0, remaining - len(text))
        rows.append(resource_row)
        jobs = f" | Jobs {self._jobs_status}" if self._jobs_status else ""
        traffic = f"  Events{jobs} | reads {self._other_reads} | saves {self._saves} | sockets {self._socket_events}"
        hint = " | Ctrl+C to stop | raw output: --plain"
        rows.append(self._paint((traffic + hint)[:width], "1;37"))
        return rows

    def _poll_summary(self, label, width):
        polls = [
            poll for path, poll in self._polls.items() if _POLL_PATHS[path] == label
        ]
        if not polls:
            return f"  {label:<6}  No checks yet", False
        failures = [poll for poll in polls if not poll["ok"]]
        # A successful poll of another endpoint must not conceal a failed one.
        latest = max(failures or polls, key=lambda poll: poll["seen"])
        count = self._poll_counts[label]
        check_label = "check" if count == 1 else "checks"
        timestamp = latest["seen"].strftime("%H:%M:%S" if width >= 66 else "%H:%M")
        text = (
            f"  {label:<6}  HTTP {latest['code']} | {count} {check_label} | {timestamp}"
        )
        if failures:
            text = f"  {label:<6}  HTTP {latest['code']} | {len(failures)} failing"
            text += f" | {timestamp} | {latest['path']}"
        elif width >= 66:
            text += f" | {latest['path']}"
        return text, bool(failures)

    def _record_poll(self, line, source):
        if source != "backend" or re.search(r"\b(WARN|WARNING|ERROR|CRITICAL)\b", line):
            return False
        if self._quiet and _SOCKET.fullmatch(line):
            self._socket_events += 1
            if self._pinned:
                self._draw_header()
            return True
        match = _ACCESS.fullmatch(line)
        if not match:
            # Float also logs a timing line for each uvicorn access record.
            # Suppress its successful duplicate without counting the poll twice.
            timing = _REQUEST_TIMING.fullmatch(line)
            if not timing and line.startswith("{"):
                try:
                    event = json.loads(line)
                    if (
                        event.get("logger") == "float.access"
                        and event.get("level") == "INFO"
                        and event.get("method") in {"GET", "HEAD", "POST"}
                    ):
                        timing = {
                            "method": event["method"],
                            "path": str(event.get("path")),
                            "code": str(int(event.get("status_code"))),
                        }
                except (TypeError, ValueError, AttributeError):
                    pass
            return bool(
                self._quiet
                and timing
                and (
                    timing["method"] != "POST"
                    or _SESSION_SAVE.fullmatch(timing["path"].split("?", 1)[0])
                )
                and (
                    timing["path"].startswith("/api/")
                    or timing["path"].split("?", 1)[0] in _POLL_PATHS
                )
                and (200 <= int(timing["code"]) < 300 or timing["code"] == "304")
            )
        # Only known read-only status routes qualify; never show query values.
        path = match["path"].split("?", 1)[0]
        if match["method"] == "POST":
            if (
                self._quiet
                and _SESSION_SAVE.fullmatch(path)
                and 200 <= int(match["code"]) < 300
            ):
                self._saves += 1
                if self._pinned:
                    self._draw_header()
                return True
            return False
        label = _POLL_PATHS.get(path)
        if label is None:
            if (
                self._quiet
                and path.startswith("/api/")
                and (200 <= int(match["code"]) < 300 or match["code"] == "304")
            ):
                self._other_reads += 1
                if self._pinned:
                    self._draw_header()
                return True
            return False
        code = int(match["code"])
        ok = 200 <= code < 300 or code == 304
        self._polls[path] = {
            "path": path,
            "code": code,
            "ok": ok,
            "seen": datetime.now(),
        }
        self._poll_counts[label] += 1
        if self._pinned:
            self._draw_header()
        # Explicit diagnostics and redirected output retain every line.
        return self._quiet and ok

    def set_endpoints(self, *, ui_url=None, api_url=None, dev=False):
        with self._lock:
            changed = (ui_url, api_url, dev) != (
                self._ui_url,
                self._api_url,
                self._dev,
            )
            first = not self._configured
            if first:
                self._startup_at = time.monotonic()
            if api_url != self._api_url:
                self._runtime_rows = None
                self._sample_due = 0.0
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
                    self._write("\n  float / local workspace\n")
                    for label, url in (("OPEN", ui_url), ("API", api_url)):
                        if url:
                            self._write(f"  {label:4}  {url}\n")
                    self._write("  Ctrl+C to stop\n\n")

    def _draw_header(self):
        # Save/restore only while holding the same lock used for log writes.
        rows = self._header(self._size.columns)
        changed = [
            (index, row)
            for index, row in enumerate(rows, 1)
            if index > len(self._drawn_rows) or row != self._drawn_rows[index - 1]
        ]
        if not changed:
            return
        self._write(
            "\x1b7"
            + "".join(f"{_ESC}{i};1H{_ESC}2K{row}" for i, row in changed)
            + "\x1b8"
        )
        self._drawn_rows = rows

    def refresh(self):
        with self._lock:
            if self._closed or not self._configured:
                return
            size = _terminal_size(self.stream)
            now = time.monotonic()
            self._check_startup_refusal(now)
            if self.want_pinned and self._restore and now >= self._memory_due:
                self._memory = _host_memory()
                self._memory_due = now + 2
            if size == self._size:
                if self._pinned:
                    self._draw_header()
                return
            was_pinned = self._pinned
            self._size = size
            self._pinned = bool(
                self.want_pinned
                and self._restore
                and size.lines >= _HEADER_ROWS + 5
                and size.columns >= 40
            )
            if self._pinned:
                # Keep the normal screen buffer: no alternate-screen log loss.
                start = _HEADER_ROWS + 1
                self._write(
                    f"{_ESC}r{_ESC}2J{_ESC}H{_ESC}{start};{size.lines}r"
                    f"{_ESC}{start};1H"
                )
                self._drawn_rows = []
                self._draw_header()
                for line in list(self._history)[-(size.lines - start) :]:
                    self._write(line + "\n")
            elif was_pinned:
                self._write(f"{_ESC}r{_ESC}2J{_ESC}H")
                for line in list(self._history)[-max(1, size.lines - 1) :]:
                    self._write(line + "\n")

    def sample_runtime(self):
        """Refresh the pinned display without blocking service output or shutdown."""
        with self._lock:
            now = time.monotonic()
            if (
                self._closed
                or not self._pinned
                or not self._api_url
                or self._sample_in_flight
                or now < self._sample_due
            ):
                return
            self._sample_in_flight = True
            api_url = self._api_url

        def sample():
            try:
                rows = _runtime_rows(api_url)
                with self._lock:
                    if self._api_url == api_url and not self._closed:
                        self._runtime_rows = rows
                        if self._pinned:
                            self._draw_header()
            finally:
                with self._lock:
                    self._sample_in_flight = False
                    self._sample_due = time.monotonic() + 10

        threading.Thread(target=sample, daemon=True).start()

    def _quiet_event(self, line, source):
        """Summarize actionable conditions; detailed output remains in plain mode."""
        request = _HTTP_EVENT.fullmatch(line) or _TIMING_EVENT.fullmatch(line)
        level = ""
        if line.startswith("{"):
            try:
                event = json.loads(line)
                if event.get("logger") == "float.access":
                    request = {
                        "path": str(event.get("path", "")),
                        "code": int(event.get("status_code")),
                        "method": str(event.get("method", "")),
                        "level": str(event.get("level", "")),
                    }
                elif isinstance(event.get("message"), str):
                    level = str(event.get("level", ""))
                    line = _clean(event["message"])
            except (TypeError, ValueError, AttributeError):
                pass
        if request:
            path, code = _label(request["path"].split("?", 1)[0]), int(request["code"])
            key = (source, request["method"], path)
            if 200 <= code < 300 or code == 304:
                if source == "backend":
                    self._ready_services.add("backend")
                if self._http_failures.pop(key, None) is not None:
                    return f"[RECOVERED] HTTP {code} {path}"
                if request["level"] in {"W", "WARNING", "E", "ERROR"}:
                    severity = (
                        "WARNING" if request["level"] in {"W", "WARNING"} else "ERROR"
                    )
                    return self._notice(source, f"HTTP {code} {path}", severity)
                return None
            if self._http_failures.get(key) == code:
                return None
            if len(self._http_failures) >= 256:
                self._http_failures.pop(next(iter(self._http_failures)))
            self._http_failures[key] = code
            return f"[ERROR] HTTP {code} {path}"

        if source == "backend" and self._api_url:
            listening = re.search(r"Uvicorn running on https?://\S+:(\d+)\b", line)
            if listening and int(listening[1]) == urlsplit(self._api_url).port:
                self._ready_services.add("backend")
        if source == "frontend" and re.search(r"\bVITE\b.*\bready in\b", line):
            self._ready_services.add("frontend")
        if source == "frontend" and self._api_url:
            refused = re.fullmatch(
                r"(?:Error:\s*)?connect ECONNREFUSED (?P<host>127\.0\.0\.1|::1|localhost):(?P<port>\d+)",
                line,
            )
            endpoint = urlsplit(self._api_url)
            if (
                refused
                and int(refused["port"]) == endpoint.port
                and endpoint.hostname in {"127.0.0.1", "::1", "localhost"}
            ):
                now = time.monotonic()
                # Separate readers can deliver an old Vite refusal just after ready.
                startup = (
                    not self._refusal_expired
                    and self._startup_at is not None
                    and now < self._startup_at + 12
                    and (self._ready_at is None or now < self._ready_at + 2)
                )
                if startup:
                    if self._pending_refusal is None:
                        self._pending_refusal = {
                            "target": (refused["host"], endpoint.port),
                            "line": line,
                            "check_at": now + 0.5,
                            "expires": min(now + 3, self._startup_at + 12),
                        }
                    return None

        if line.startswith("Traceback (most recent call last):"):
            self._tracebacks.add(source)
            return None
        traceback_end = source in self._tracebacks and line and not line[0].isspace()
        if traceback_end:
            if line.startswith(("During handling of", "The above exception")):
                return None
            self._tracebacks.discard(source)
        warning = level in {"WARN", "WARNING"} or bool(
            re.search(r"\bWARN(?:ING)?\b|\| W \|", line, re.IGNORECASE)
        )
        failure = level in {"ERROR", "CRITICAL"} or bool(
            _PROBLEM.search(line) or re.search(r"\| E \|", line)
        )
        exit_code = re.search(r"\bexited with code (-?\d+)\b", line)
        failure = failure or bool(exit_code and int(exit_code[1])) or traceback_end
        stopping = (
            source == "float" and "Received signal, shutting down services" in line
        )
        if not traceback_end and not exit_code and not stopping:
            # Payload counters such as {'failed': 0} do not change an INFO record's level.
            if level == "INFO" or re.match(r"^\d{2}:\d{2}:\d{2} \| I \| ", line):
                return None
            if re.search(r"\[vite\]\s+(?:ws|http) proxy error:\s*$", line):
                return (
                    None  # The following connection error contains the useful detail.
                )
        if not (warning or failure or stopping):
            return None
        text = re.sub(r"^\d{2}:\d{2}:\d{2} \| [IWE] \| ", "", line)
        text = re.sub(r"^\d{1,2}:\d{2}:\d{2}(?:\s+[ap]\.?m\.?)?\s+", "", text)
        text = re.sub(
            r"^(?:\[(?:INFO|WARN|WARNING|ERROR|CRITICAL)\]|(?:INFO|WARNING|ERROR|CRITICAL):)\s*",
            "",
            text,
        )
        if stopping:
            text = "Stopping float."
        severity = "INFO" if stopping else "WARNING" if warning else "ERROR"
        return self._notice(source, text, severity)

    def _notice(self, source, text, severity):
        key = (source, text, severity)
        if key in self._notices:
            return None
        if len(self._notices) >= 256:
            self._notices.pop(next(iter(self._notices)))
        self._notices[key] = True
        return f"[{severity}] {text}"

    def _check_startup_refusal(self, now):
        pending = self._pending_refusal
        if pending is None or now < pending["check_at"]:
            return
        try:
            with socket.create_connection(pending["target"], timeout=0.15):
                pass
        except OSError:
            if now < pending["expires"]:
                pending["check_at"] = now + 0.5
                return
            self._pending_refusal = None
            self._refusal_expired = True
            event = self._notice("frontend", pending["line"], "ERROR")
            if event is not None:
                self._write_event(event, "frontend")
        else:
            self._pending_refusal = None

    def _ready_event(self):
        required = set()
        if self._api_url:
            required.add("backend")
        if self._ui_url:
            required.add("frontend")
        if not self._ready_announced and required and required <= self._ready_services:
            self._ready_announced = True
            self._ready_at = time.monotonic()
            return "[READY] float is ready. Open the link above."
        return None

    def set_jobs_status(self, status):
        with self._lock:
            self._jobs_status = _label(status)
            if self._pinned:
                self._draw_header()

    def log(self, message, *, source="float", diagnostic=False):
        with self._lock:
            self.refresh()
            if diagnostic and self._quiet:
                return
            for line in _clean(str(message)).splitlines() or [""]:
                self._record_poll(line, source)
                events = [line]
                if self._quiet:
                    events = [self._quiet_event(line, source), self._ready_event()]
                for event in events:
                    if event is not None:
                        self._write_event(event, source)

    def _write_event(self, line, source):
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

    def popen(self, command, *, source, diagnostic=False, **kwargs):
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
                    self.log(line.rstrip("\r\n"), source=source, diagnostic=diagnostic)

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
