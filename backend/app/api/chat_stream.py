"""对话分析 SSE 流式接口（POST /api/chat/stream）。

SSE 帧格式：
    event: <event_type>
    data: {"run_id": "...", "timestamp": "...", "payload": {...}}

标准事件：run_started / route_decision / plan_created / plan_replanned / thought /
tool_call / tool_outcome / hitl_required / hitl_resolved / token_usage / report_final / error / done。
"""

from __future__ import annotations

import json
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.api.state import get_state
from app.schemas.api import ChatRequest
from app.storage.repository import utc_now_iso

router = APIRouter(prefix="/api", tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_sse_event(event_type: str, payload: dict, *, run_id: str | None = None) -> str:
    envelope = {
        "run_id": run_id or payload.get("run_id") or "",
        "timestamp": utc_now_iso(),
        "payload": payload,
    }
    data = json.dumps(envelope, ensure_ascii=False, default=str)
    return f"event: {event_type}\ndata: {data}\n\n"


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    state = get_state(request)
    session_id = req.session_id or f"sess_{uuid4().hex[:12]}"

    async def event_generator():
        async for event_type, payload in state.engine.stream(
            session_id, req.dataset_id, req.message, force_mode=req.force_mode
        ):
            yield format_sse_event(event_type, payload, run_id=payload.get("run_id"))

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )