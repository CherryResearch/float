"""Best-effort UI receipts. An absent receipt says nothing about delivery."""

from app.utils import tool_display_receipts as receipts
from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

router = APIRouter()


@router.post("/chat/tool-display-receipt", status_code=204)
async def tool_display_receipt(request: Request):
    empty = Response(status_code=204, headers={"Cache-Control": "no-store"})
    try:
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
            or request.headers.get("sec-fetch-site") == "cross-site"
            or "no-store" in request.headers.get("cache-control", "").lower()
            or int(request.headers.get("content-length", "0")) > receipts.MAX_BODY
            or not receipts.budget.admit()
        ):
            return empty
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > receipts.MAX_BODY:
                return empty
            body.extend(chunk)
        observation = receipts.DisplayReceipt.model_validate_json(body, strict=True)
        await run_in_threadpool(receipts.record, observation)
    except Exception:
        # Never reflect validation inputs, missing transcripts or diagnostic I/O
        # failures into logs or chat. The receipt endpoint changes no chat state.
        pass
    return empty
