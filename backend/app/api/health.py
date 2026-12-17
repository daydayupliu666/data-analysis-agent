"""健康检查接口。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from app.api.state import get_state
from app.schemas.api import HealthResponse

router = APIRouter(prefix="/api", tags=["health"])

APP_VERSION = "0.1.0"


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    state = get_state(request)
    sqlite_ok = await asyncio.to_thread(state.repository.ping)
    chroma_ok = bool(getattr(state.long_term, "chroma_ok", False))
    chroma_degraded = bool(getattr(state.long_term, "chroma_degraded", False))
    return HealthResponse(
        status="ok" if sqlite_ok else "degraded",
        sqlite_ok=sqlite_ok,
        chroma_ok=chroma_ok,
        chroma_degraded=chroma_degraded,
        llm_mode=state.settings.llm_mode,
        version=APP_VERSION,
    )