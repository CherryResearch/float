import os
from typing import Any, Dict

import requests

DEFAULT_REALTIME_SESSION_URL = "https://api.openai.com/v1/realtime/client_secrets"
DEFAULT_REALTIME_CONNECT_URL = "https://api.openai.com/v1/realtime/calls"
DEFAULT_REALTIME_MODEL = "gpt-realtime-2.1"
DEFAULT_REALTIME_VOICE = "alloy"
DEFAULT_REALTIME_TRANSCRIPTION_MODEL = "gpt-realtime-whisper"
REALTIME_TRANSCRIPTION_MODELS = {
    "gpt-realtime-whisper",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
}
REALTIME_VOICE_OPTIONS = {
    "alloy",
    "ash",
    "ballad",
    "cedar",
    "coral",
    "echo",
    "marin",
    "sage",
    "shimmer",
    "verse",
}


def _realtime_transcription_model_from_stt(value: Any) -> str:
    raw = str(value or "").strip()
    normalized = raw.lower()
    if not normalized:
        return ""
    if normalized.startswith("api:"):
        raw = raw[4:].strip()
        normalized = raw.lower()
    if normalized in REALTIME_TRANSCRIPTION_MODELS:
        return raw
    if normalized.startswith("gpt-4o") and "transcribe" in normalized:
        return raw
    return ""


def _normalize_realtime_reasoning_effort(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"low", "medium", "high", "xhigh"}:
        return raw
    return ""


def _realtime_model_supports_reasoning(value: Any) -> bool:
    normalized = str(value or "").strip().lower()
    return normalized.startswith("gpt-realtime-2")


def _normalize_realtime_tracing(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"auto", "true", "1", "yes", "on"}:
        return "auto"
    return ""


class OpenAIRealtime:
    def __init__(self, config: dict):
        self.config = config
        # OpenAI Realtime specific configuration
        self.openai_api_key = config.get("api_key") or os.getenv("OPENAI_API_KEY", "")
        self.realtime_model = (
            str(config.get("realtime_model") or "").strip() or DEFAULT_REALTIME_MODEL
        )
        self.realtime_voice = config.get(
            "realtime_voice",
            config.get("voice_model", DEFAULT_REALTIME_VOICE),
        )
        self.realtime_base_url = config.get(
            "realtime_base_url", DEFAULT_REALTIME_SESSION_URL
        )
        self.realtime_connect_url = config.get(
            "realtime_connect_url", DEFAULT_REALTIME_CONNECT_URL
        )
        explicit_realtime_stt = str(
            config.get("realtime_transcription_model")
            or os.getenv("OPENAI_REALTIME_TRANSCRIPTION_MODEL", "")
        ).strip()
        inherited_realtime_stt = _realtime_transcription_model_from_stt(
            config.get("stt_model")
        )
        self.realtime_transcription_model = (
            explicit_realtime_stt
            or inherited_realtime_stt
            or DEFAULT_REALTIME_TRANSCRIPTION_MODEL
        )
        self.realtime_reasoning_effort = _normalize_realtime_reasoning_effort(
            config.get("realtime_reasoning_effort")
            or os.getenv("OPENAI_REALTIME_REASONING_EFFORT", "")
        )
        self.realtime_tracing = _normalize_realtime_tracing(
            config.get("realtime_tracing") or os.getenv("OPENAI_REALTIME_TRACING", "")
        )
        self.realtime_transcription_logprobs = bool(
            config.get("realtime_transcription_logprobs")
            or str(os.getenv("OPENAI_REALTIME_TRANSCRIPTION_LOGPROBS", ""))
            .strip()
            .lower()
            in {"1", "true", "yes", "on"}
        )
        self.realtime_timeout = int(os.getenv("OPENAI_REALTIME_TIMEOUT", "10"))
        self.realtime_ttl_seconds = int(os.getenv("OPENAI_REALTIME_TTL_SECONDS", "600"))
        self.realtime_turn_detection = (
            os.getenv("OPENAI_REALTIME_TURN_DETECTION", "server_vad").strip()
            or "server_vad"
        )

    def _normalize_realtime_voice(self, voice: str | None) -> str:
        normalized = str(voice or "").strip().lower()
        if normalized in REALTIME_VOICE_OPTIONS:
            return normalized
        return DEFAULT_REALTIME_VOICE

    def connect(self, *, reasoning_effort: str | None = None) -> Dict[str, Any]:
        if not self.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required for realtime streaming")

        voice = self._normalize_realtime_voice(self.realtime_voice)
        session_payload: Dict[str, Any] = {
            "type": "realtime",
            "model": self.realtime_model,
            "audio": {
                "input": {
                    "turn_detection": {
                        "type": self.realtime_turn_detection,
                        "create_response": False,
                        "interrupt_response": True,
                    },
                    "transcription": {
                        "model": self.realtime_transcription_model,
                    },
                },
                "output": {
                    "voice": voice,
                },
            },
        }
        instructions = str(self.config.get("system_prompt") or "").strip()
        if instructions:
            session_payload["instructions"] = instructions
        effective_reasoning_effort = (
            _normalize_realtime_reasoning_effort(reasoning_effort)
            or self.realtime_reasoning_effort
        )
        if effective_reasoning_effort and _realtime_model_supports_reasoning(
            self.realtime_model
        ):
            session_payload["reasoning"] = {"effort": effective_reasoning_effort}
        if self.realtime_tracing:
            session_payload["tracing"] = self.realtime_tracing
        if self.realtime_transcription_logprobs:
            session_payload["include"] = ["item.input_audio_transcription.logprobs"]
        payload = {
            "session": session_payload,
        }
        if self.realtime_ttl_seconds > 0:
            payload["expires_after"] = {
                "anchor": "created_at",
                "seconds": self.realtime_ttl_seconds,
            }
        headers = {
            "Authorization": f"Bearer {self.openai_api_key}",
            "Content-Type": "application/json",
        }
        try:
            response = requests.post(
                self.realtime_base_url,
                headers=headers,
                json=payload,
                timeout=self.realtime_timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            detail = ""
            if exc.response is not None:
                try:
                    detail = exc.response.text
                except Exception:
                    detail = ""
            message = "OpenAI Realtime session creation failed"
            if detail:
                message = f"{message}: {detail}"
            raise RuntimeError(message) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(
                "OpenAI Realtime returned an invalid session response"
            ) from exc
        if not isinstance(data, dict):
            raise RuntimeError("OpenAI Realtime returned an invalid session response")
        session_data = (
            data.get("session") if isinstance(data.get("session"), dict) else data
        )
        candidates = [data.get("value")]
        for source in (data, session_data):
            secret = source.get("client_secret")
            candidates.append(
                secret.get("value") if isinstance(secret, dict) else secret
            )
        for value in candidates:
            if isinstance(value, str) and value.strip():
                client_secret = value.strip()
                break
        else:
            raise RuntimeError(
                "OpenAI Realtime session response did not include a client secret"
            )
        client_secret_expires_at = None
        if isinstance(session_data, dict) and isinstance(
            session_data.get("client_secret"), dict
        ):
            client_secret_expires_at = session_data["client_secret"].get("expires_at")
        result = {
            "provider": "openai-realtime",
            "protocol": "openai-realtime",
            "transport": "webrtc",
            "url": self.realtime_connect_url,
            "client_secret": client_secret,
            "expires_at": data.get("expires_at")
            or client_secret_expires_at
            or session_data.get("expires_at"),
            "session": session_data,
            "session_id": session_data.get("id"),
            "mode": "api",
            "response_model": session_data.get("model") or self.realtime_model,
            "voice": voice,
        }
        if effective_reasoning_effort and _realtime_model_supports_reasoning(
            self.realtime_model
        ):
            result["reasoning_effort"] = effective_reasoning_effort
        return result
