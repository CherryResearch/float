import os
import uuid
from typing import Any, Dict

from app.model_registry import model_supports_images

from .livekit_room import LiveKitRoom
from .openai_live import OpenAILive
from .openai_realtime import OpenAIRealtime

DEFAULT_LIVE_AGENT_MODE = "local"


def _first_non_empty(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def normalize_stream_backend(value: Any) -> str:
    # Preserve explicit unknown IDs so a local or third-party choice cannot open a hosted call.
    return str(value or "").strip().lower() or "api"


def _normalize_live_agent_mode(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"api", "local", "server"}:
        return raw
    return DEFAULT_LIVE_AGENT_MODE


class LiveSessionService:
    """Select a voice protocol and report the models used by the session."""

    def __init__(self, config: dict):
        self.mode = normalize_stream_backend(config.get("stream_backend"))
        self.config = config
        self.realtime = OpenAIRealtime(config)
        self.live = OpenAILive(config.get("api_key") or os.getenv("OPENAI_API_KEY", ""))
        self.room = LiveKitRoom(config)
        self.live_agent_mode = _normalize_live_agent_mode(config.get("live_agent_mode"))
        self.live_agent_model = _first_non_empty(config.get("live_agent_model"))
        self.live_multimodal_model = _first_non_empty(
            config.get("live_multimodal_model")
        )
        self.caption_model = _first_non_empty(config.get("vision_model"))
        self.provider_preferred_model = _first_non_empty(
            config.get("local_provider_preferred_model")
        )

    @property
    def realtime_model(self) -> str:
        return self.realtime.realtime_model

    @property
    def realtime_voice(self) -> str:
        return self.realtime.realtime_voice

    @property
    def realtime_transcription_model(self) -> str:
        return self.realtime.realtime_transcription_model

    def _resolve_live_multimodal_model(self, response_model: str) -> str:
        if self.live_multimodal_model:
            return self.live_multimodal_model
        if response_model and model_supports_images(response_model):
            return response_model
        if (
            self.provider_preferred_model
            and self.provider_preferred_model != response_model
            and model_supports_images(self.provider_preferred_model)
        ):
            return self.provider_preferred_model
        return ""

    def _attach_live_runtime(self, payload: dict) -> dict:
        provider = payload["provider"]
        model = _first_non_empty(
            payload.get("response_model"),
            self.live_agent_model,
            self.provider_preferred_model,
        )
        audio_only = provider == "openai-live"
        caption = "" if audio_only else self.caption_model
        visual_model = "" if audio_only else self._resolve_live_multimodal_model(model)
        runtime = {
            "source": "live",
            "transport_backend": self.mode,
            "provider": provider,
            "mode": payload.get("mode") or self.live_agent_mode,
            "response_model": model,
            "multimodal_model": visual_model,
            "caption_model": caption,
            "stt_model": ""
            if audio_only
            else _first_non_empty(self.config.get("stt_model")),
            "realtime_transcription_model": ""
            if audio_only
            else self.realtime_transcription_model,
            "tts_model": ""
            if audio_only
            else _first_non_empty(self.config.get("tts_model")),
            "voice_model": _first_non_empty(
                payload.get("voice"), self.config.get("voice_model")
            ),
            "supports_visual_input": bool(visual_model or caption),
        }
        effort = payload.pop("reasoning_effort", None)
        if provider == "openai-realtime" and effort:
            runtime["realtime_reasoning_effort"] = effort
        return {
            **payload,
            "runtime": runtime,
            "source": "live",
            "mode": runtime["mode"],
            "model": model,
            "response_model": model,
            "multimodal_model": visual_model,
            "caption_model": caption,
        }

    def connect(
        self, identity: str, room: str, *, reasoning_effort: str | None = None
    ) -> Dict[str, Any]:
        if self.mode == "api":
            payload = self.realtime.connect(reasoning_effort=reasoning_effort)
        elif self.mode == "gpt-live":
            payload = self.live.describe()
        elif self.mode == "livekit":
            payload = self.room.connect(identity, room)
        elif self.mode == "local":
            payload = {
                "provider": "float-local-live",
                "protocol": "local-bridge",
                "transport": "local-bridge",
                "session_id": f"local-live-{uuid.uuid4()}",
                "identity": identity,
                "room": room,
                "status": "planned",
                "detail": "Local live bridge is selected, but browser duplex audio is not wired yet.",
            }
        else:
            raise RuntimeError(f"Unsupported live streaming backend: {self.mode}")
        return self._attach_live_runtime(payload)

    def exchange_live_offer(self, sdp: str) -> dict:
        if self.mode != "gpt-live":
            raise ValueError("GPT-Live is no longer the selected voice connection.")
        return self.live.exchange_offer(
            sdp, instructions=self.config.get("system_prompt")
        )

    @property
    def is_api_mode(self) -> bool:
        return self.mode in {"api", "gpt-live"}
