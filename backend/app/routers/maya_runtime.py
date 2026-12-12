"""Maya-specific controls for the selected Server/LAN endpoint."""

from typing import Optional

from app.services.maya_runtime_service import MayaRuntimeError, maya_runtime
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

router = APIRouter()


class MayaControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_url: Optional[str] = Field(default=None, max_length=2048)
    preset_id: Optional[str] = Field(default=None, max_length=128)
    model: Optional[str] = Field(default=None, max_length=512)


class MayaContextRequest(MayaControlRequest):
    context_length: int = Field(
        ge=1,
        le=2_000_000,
        strict=True,
    )


async def _runtime(
    request, *, payload=None, action=None, server_url=None, preset_id=None
):
    values = (
        payload.model_dump()
        if payload is not None
        else {"server_url": server_url, "preset_id": preset_id}
    )
    try:
        return await run_in_threadpool(
            maya_runtime, request.app.state.config, action=action, **values
        )
    except MayaRuntimeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/llm/maya/status")
async def maya_status(
    request: Request,
    server_url: Optional[str] = Query(default=None, max_length=2048),
    preset_id: Optional[str] = Query(default=None, max_length=128),
):
    return await _runtime(request, server_url=server_url, preset_id=preset_id)


@router.post("/llm/maya/load")
async def maya_load(request: Request, payload: MayaControlRequest):
    return await _runtime(request, payload=payload, action="load")


@router.post("/llm/maya/unload")
async def maya_unload(request: Request, payload: MayaControlRequest):
    return await _runtime(request, payload=payload, action="unload")


@router.post("/llm/maya/context")
async def maya_context(request: Request, payload: MayaContextRequest):
    return await _runtime(request, payload=payload, action="context")
