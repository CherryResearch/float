"""Compatibility endpoints for the former streaming prototype."""

from config import load_model_catalog
from fastapi import APIRouter, HTTPException, WebSocket

router = APIRouter(prefix="/live", tags=["live"])

RETIRED_REASON = (
    "Prototype stream retired. Start Chat voice through /api/voice/connect."
)


@router.post("/session", deprecated=True)
def negotiate(check_health: bool = False):
    """Keep the catalog discovery contract without promising a media connection."""
    catalog = load_model_catalog()
    names = dict.fromkeys([*(catalog.workflows or {}), *(catalog.defaults or {})])
    return {
        "provider": catalog.provider,
        "status": "catalog_only",
        "detail": RETIRED_REASON,
        "readiness": {
            name: catalog.readiness(name, check_health=check_health) for name in names
        },
    }


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    await websocket.close(code=1008, reason=RETIRED_REASON)


@router.post("/image", deprecated=True)
@router.post("/worker-event", deprecated=True)
def retired_prototype():
    raise HTTPException(status_code=410, detail=RETIRED_REASON)
