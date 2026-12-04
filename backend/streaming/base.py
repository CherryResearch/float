from __future__ import annotations

from typing import Dict

from app.utils.blob_store import put_asset


def store_stream_capture(
    data: bytes,
    *,
    filename: str,
    capture_source: str = "stream",
) -> Dict[str, str]:
    """Persist a future live-mode capture under `data/files/screenshots`."""

    payload = put_asset(data, filename=filename, origin="screenshot")
    payload["capture_source"] = capture_source
    return payload
