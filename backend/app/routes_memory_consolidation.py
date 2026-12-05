from __future__ import annotations

import asyncio
from typing import Literal

from app.services.memory_consolidation import MemoryConsolidation, ReviewConflict
from app.utils.device_visibility import require_private_memory
from app.utils.memory_store import SQLITE_EXTENSIONS
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

router = APIRouter(
    prefix="/memory-consolidation",
    tags=["Memory"],
    dependencies=[Depends(require_private_memory)],
)


def _service(request: Request) -> MemoryConsolidation:
    manager = getattr(request.app.state, "memory_manager", None)
    path = getattr(manager, "_store_path", None)
    if path is None or path.suffix.lower() not in SQLITE_EXTENSIONS:
        raise HTTPException(
            503, "Consolidation needs a persistent SQLite memory store."
        )
    return MemoryConsolidation(path)


class ReviewDecision(BaseModel):
    decision: Literal["accept", "dismiss", "reopen"]
    revision: str | None = None


@router.get("/review")
def review_queue(
    request: Request,
    status: Literal["pending", "accepted", "dismissed", "stale"] = "pending",
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return _service(request).page(status, limit, offset)


@router.post("/review/{proposal_id}")
async def review(request: Request, proposal_id: str, payload: ReviewDecision):
    def apply():
        return _service(request).decide(
            proposal_id, payload.decision, revision=payload.revision
        )

    try:
        proposal = await asyncio.to_thread(apply)
    except KeyError as exc:
        raise HTTPException(404, "Review suggestion not found.") from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        wakeup = getattr(request.app.state, "memory_consolidation_wakeup", None)
        if wakeup is not None:
            wakeup.set()
    return {"proposal": proposal}


@router.get("/graph")
def working_graph(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str = Query("", max_length=200),
):
    page = _service(request).page("accepted", limit, offset, query=q)
    page["edges"] = page.pop("proposals")
    return page
