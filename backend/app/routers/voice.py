import asyncio
import base64
from typing import Literal, Optional, Union

from app import config as app_config
from app.services.live.session import LiveSessionService
from app.services.stt_service import STTService
from app.services.tts_service import TTSService
from app.tasks import process_livekit_audio
from app.workflow_profiles import resolve_workflow_profile
from fastapi import APIRouter
from fastapi import File as UploadFileType
from fastapi import Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

router = APIRouter(prefix="/voice", tags=["voice"])
tts_service = TTSService()
stt_service = STTService()


class VoiceConnect(BaseModel):
    identity: str
    room: str = "float"
    thinking: Optional[Union[bool, str, float]] = None
    workflow: Optional[str] = None


class VoiceTtsRequest(BaseModel):
    text: str = Field(..., min_length=1)
    model: Optional[str] = None
    voice: Optional[str] = None
    audio_format: Literal["mp3", "opus", "aac", "flac", "wav", "wave", "pcm"] = "wav"


@router.post("/tts")
async def voice_tts(request: Request, payload: VoiceTtsRequest):
    """Synthesize speech for the supplied text."""
    cfg = request.app.state.config if request else app_config.load_config()
    try:
        result = await asyncio.to_thread(
            tts_service.synthesize,
            payload.text,
            cfg,
            model=payload.model,
            voice=payload.voice,
            audio_format=payload.audio_format or "wav",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    audio_b64 = base64.b64encode(result.audio).decode("ascii")
    return {
        "audio_b64": audio_b64,
        "content_type": result.content_type,
        "provider": result.provider,
        "model": result.model,
        "voice": result.voice,
        "sample_rate": result.sample_rate,
    }


@router.post("/transcribe")
async def voice_transcribe(
    request: Request,
    file: UploadFile = UploadFileType(...),
    model: Optional[str] = Form(None),
):
    """Transcribe a short uploaded recording for the normal chat mic button."""
    cfg = request.app.state.config if request else app_config.load_config()
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="No audio data was received.")
    selected_model = (
        str(model or cfg.get("stt_model") or "whisper-1").strip() or "whisper-1"
    )
    filename = str(file.filename or "recording.webm").strip() or "recording.webm"
    content_type = str(file.content_type or "audio/webm").strip() or "audio/webm"
    try:
        result = await asyncio.to_thread(
            stt_service.transcribe,
            data,
            cfg,
            model=selected_model,
            filename=filename,
            content_type=content_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"text": result.text, "model": result.model, "provider": result.provider}


@router.post("/connect")
async def voice_connect(request: Request, payload: VoiceConnect):
    """Return connection details for the configured streaming backend."""
    from app.routes import _reasoning_payload_for_model

    svc: LiveSessionService = request.app.state.livekit_service
    reasoning = _reasoning_payload_for_model(
        payload.thinking,
        model=getattr(svc, "realtime_model", None),
    )
    if reasoning is None:
        workflow = resolve_workflow_profile(payload.workflow)
        workflow_thinking = str(workflow.get("thinking_default") or "auto").strip()
        reasoning = _reasoning_payload_for_model(
            None if workflow_thinking == "auto" else workflow_thinking,
            model=getattr(svc, "realtime_model", None),
        )
    reasoning_effort = (
        str(reasoning.get("effort") or "").strip()
        if isinstance(reasoning, dict)
        else None
    )
    try:
        return await asyncio.to_thread(
            svc.connect,
            payload.identity,
            payload.room,
            reasoning_effort=reasoning_effort or None,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/stream")
async def voice_stream(request: Request, file: UploadFile = UploadFileType(...)):
    """Process an uploaded audio chunk via the async worker (LiveKit mode)."""
    svc: LiveSessionService = request.app.state.livekit_service
    if getattr(svc, "is_api_mode", False):
        raise HTTPException(
            status_code=501,
            detail="Realtime API handles streaming directly; voice uploads disabled in light mode",
        )
    if getattr(svc, "mode", "") != "livekit":
        raise HTTPException(
            status_code=501,
            detail="Voice uploads are only implemented for LiveKit mode right now",
        )
    data = await file.read()
    task = process_livekit_audio.delay(data)
    return {"task_id": task.id}


class LiveOffer(BaseModel):
    sdp: str = Field(min_length=1, max_length=65536)


@router.post("/live/offer", status_code=201)
def exchange_live_offer(request: Request, offer: LiveOffer):
    """Exchange the browser's offer under the currently selected live protocol."""
    if not offer.sdp.strip():
        raise HTTPException(status_code=422, detail="An SDP offer is required.")
    service: LiveSessionService = request.app.state.livekit_service
    try:
        return service.exchange_live_offer(offer.sdp)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
