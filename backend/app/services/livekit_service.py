"""Compatibility import for callers of the original voice service."""

from .live.openai_realtime import (
    DEFAULT_REALTIME_CONNECT_URL,
    DEFAULT_REALTIME_MODEL,
    DEFAULT_REALTIME_SESSION_URL,
    DEFAULT_REALTIME_VOICE,
)
from .live.session import LiveSessionService as LiveKitService

__all__ = [
    "DEFAULT_REALTIME_CONNECT_URL",
    "DEFAULT_REALTIME_MODEL",
    "DEFAULT_REALTIME_SESSION_URL",
    "DEFAULT_REALTIME_VOICE",
    "LiveKitService",
]
