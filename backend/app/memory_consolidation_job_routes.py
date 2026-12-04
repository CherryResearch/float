"""Local job controls for the Memory workspace."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Literal

from app.services.memory_consolidation import MemoryConsolidation
from app.services.memory_consolidation_job import JobConflict, MemoryConsolidationJob
from app.utils.device_visibility import require_private_memory
from app.utils.memory_store import SQLITE_EXTENSIONS
from app.utils.memory_versions import MemoryVersions
from fastapi import APIRouter, Depends, HTTPException, Request

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/memory-consolidation", dependencies=[Depends(require_private_memory)]
)


def _store_path(app):
    path = getattr(getattr(app.state, "memory_manager", None), "_store_path", None)
    if path and Path(path).suffix.lower() in SQLITE_EXTENSIONS:
        return Path(path)
    return None


def _get_job(app):
    path = _store_path(app)
    if path is None:
        raise HTTPException(
            409, "Memory consolidation requires a local SQLite memory store."
        )
    job = getattr(app.state, "memory_consolidation_job", None)
    if job is None or job.path != path:
        job = MemoryConsolidationJob(path, getattr(app.state, "work_run_store", None))
        app.state.memory_consolidation_job = job
    return job


def memory_console_record(app):
    try:
        return MemoryConsolidationJob.console_record(_store_path(app))
    except (OSError, sqlite3.Error):
        logger.warning("Could not read the memory check for the agent console")
        return None


async def _notify_console(app, job):
    # Broadcast only an invalidation. The snapshot checks the viewer's device.
    broker = getattr(app.state, "thought_broker", None)
    if broker is None:
        return
    status = await asyncio.to_thread(job.status)
    signature = (status.get("id"), status["state"])
    if signature != getattr(app.state, "last_memory_console_state", None):
        app.state.last_memory_console_state = signature
        await broker.publish({"type": "agent_console_refresh"})


def _wakeup(app):
    event = getattr(app.state, "memory_consolidation_wakeup", None)
    if event is None:
        event = asyncio.Event()
        app.state.memory_consolidation_wakeup = event
    return event


@router.get("/job")
def current_job(request: Request):
    return _get_job(request.app).status()


@router.post("/job")
async def start_job(request: Request):
    job = await asyncio.to_thread(_get_job, request.app)
    state = await asyncio.to_thread(job.start)
    await _notify_console(request.app, job)
    _wakeup(request.app).set()
    return state


@router.post("/job/{job_id}/{action}")
async def control_job(
    request: Request, job_id: str, action: Literal["pause", "resume"]
):
    job = await asyncio.to_thread(_get_job, request.app)
    try:
        state = await asyncio.to_thread(job.control, job_id, action)
    except JobConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    await _notify_console(request.app, job)
    _wakeup(request.app).set()
    return state


async def run_memory_checks(app):
    """Resume only an explicitly started job. Calendar remains the scheduler."""
    wakeup = _wakeup(app)
    next_expiry_check = 0
    next_selection_check = 0
    while True:
        wakeup.clear()
        active = False
        try:
            path = _store_path(app)
            now = asyncio.get_running_loop().time()
            if path is not None and path.is_file() and now >= next_selection_check:
                upgrading = await asyncio.to_thread(
                    MemoryConsolidation.upgrade_existing, path
                )
                next_selection_check = now if upgrading else now + 3600
                active = upgrading
            if path is not None and path.is_file() and now >= next_expiry_check:
                await asyncio.to_thread(MemoryVersions(path).maintain)
                next_expiry_check = now + 3600
            if path is not None and await asyncio.to_thread(
                MemoryConsolidationJob.needs_tick,
                path.resolve(),
                publish_receipts=getattr(app.state, "work_run_store", None) is not None,
            ):
                job = await asyncio.to_thread(_get_job, app)
                active = await asyncio.to_thread(job.step) or active
                await _notify_console(app, job)
                try:
                    await asyncio.to_thread(job.publish_receipts)
                except (OSError, sqlite3.Error):
                    logger.warning("Memory check Activity receipt is pending")
        except (sqlite3.Error, OSError):
            logger.warning("Memory check store unavailable; will retry")
        if active:
            # Give incoming edits and a pause request an opportunity between batches.
            await asyncio.sleep(0.1)
        else:
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=30)
            except TimeoutError:
                pass
