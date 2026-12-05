"""Explicit local review and erasure of private source revisions."""

from typing import Literal

from app.services.memory_history_search import search_history
from app.utils.device_visibility import require_private_memory
from app.utils.memory_store import SQLITE_EXTENSIONS
from app.utils.memory_versions import MemoryVersions
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

router = APIRouter(
    prefix="/memory-versions", dependencies=[Depends(require_private_memory)]
)


def _versions(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    path = getattr(
        getattr(request.app.state, "memory_manager", None), "_store_path", None
    )
    if path is None or path.suffix.lower() not in SQLITE_EXTENSIONS:
        raise HTTPException(409, "Source history requires a local SQLite memory store.")
    return MemoryVersions(path)


class Retention(BaseModel):
    days: Literal[-1, 0, 7, 30, 90, 365, 1095, 1825]


class HistorySearch(BaseModel):
    query: str | None = Field(None, max_length=200)
    key: str | None = Field(None, min_length=1, max_length=1024)
    version_id: int | None = Field(None, ge=1, le=2**63 - 1, strict=True)
    proposal_id: str | None = Field(None, min_length=1, max_length=128)
    limit: int = Field(20, ge=1, le=50)
    cursor: str | None = Field(None, max_length=160)


@router.post("/search")
def search_private_history(payload: HistorySearch, versions=Depends(_versions)):
    try:
        return search_history(versions.path, **payload.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/policy")
def get_policy(versions=Depends(_versions)):
    return versions.policy()


@router.put("/policy")
def update_policy(payload: Retention, versions=Depends(_versions)):
    return versions.set_retention(payload.days)


@router.get("")
def list_versions(
    key: str,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    versions=Depends(_versions),
):
    return versions.page(key, limit, offset)


@router.delete("")
def delete_versions(
    key: str, version_id: int | None = Query(None, ge=1), versions=Depends(_versions)
):
    return versions.remove(key, version_id)
