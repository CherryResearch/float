"""Shared model identity rules for provider responses and streamed output."""

from __future__ import annotations

import re
from typing import Any

from ..local_providers.manager import PROVIDER_MARKERS
from ..model_registry import resolve_model_alias


def normalize_model_identity(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    canonical = str(resolve_model_alias(raw) or raw).strip().lower()
    for prefix in (
        "openai/",
        "google/",
        "meta/",
        "microsoft/",
        "anthropic/",
        "local/",
        "server/",
    ):
        if canonical.startswith(prefix):
            canonical = canonical.split("/", 1)[1]
    if canonical in PROVIDER_MARKERS:
        return ""
    return re.sub(r"[^a-z0-9]+", "", canonical)


def model_identities_match(requested: Any, received: Any) -> bool:
    normalized_requested = normalize_model_identity(requested)
    normalized_received = normalize_model_identity(received)
    if not normalized_requested or not normalized_received:
        return False
    if normalized_requested == normalized_received:
        return True
    return normalized_requested.startswith(
        normalized_received
    ) or normalized_received.startswith(normalized_requested)
