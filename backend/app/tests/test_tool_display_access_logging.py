import io
import logging

from app.utils import telemetry
from uvicorn.config import LOGGING_CONFIG
from uvicorn.logging import AccessFormatter


def test_uvicorn_access_omits_only_display_posts_after_reconfiguration(monkeypatch):
    # Use Uvicorn's real formatter and positional arguments without changing
    # the test process's existing root handlers or opening a log file.
    root = logging.RootLogger(logging.INFO)
    registry = logging.Manager(root)
    monkeypatch.setattr(
        logging,
        "getLogger",
        lambda name=None: registry.getLogger(name) if name else root,
    )
    for _ in range(2):
        telemetry.configure_logging({"file_log_level": "OFF", "log_format": "console"})
    access = registry.getLogger("uvicorn.access")
    assert len(access.filters) == 1
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(
        AccessFormatter(LOGGING_CONFIG["formatters"]["access"]["fmt"], use_colors=False)
    )
    access.addHandler(handler)
    access.propagate = False
    path = "/api/chat/tool-display-receipt"
    for method, target in [
        ("POST", path),
        ("POST", path + "?private=query"),
        ("POST", "/chat/tool-display-receipt"),
        ("GET", path),
        ("POST", path + "-other"),
        ("POST", "/elsewhere?ref=" + path),
    ]:
        access.info('%s - "%s %s HTTP/%s" %d', "local:1234", method, target, "1.1", 204)
    lines = output.getvalue().splitlines()
    assert len(lines) == 3
    assert f"GET {path} HTTP" in lines[0]
    assert f"POST {path}-other HTTP" in lines[1]
    assert f"POST /elsewhere?ref={path} HTTP" in lines[2]
    assert access.filter(logging.makeLogRecord({"msg": "unrelated startup event"}))
