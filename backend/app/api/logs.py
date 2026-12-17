"""运行日志、会话与 Token 统计查询接口（均从 SQLite 读取，离线可溯源）。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.api.state import get_state

router = APIRouter(prefix="/api", tags=["logs"])


@router.get("/logs/{session_id}")
async def get_session_logs(session_id: str, request: Request) -> dict[str, Any]:
    state = get_state(request)
    logs = await asyncio.to_thread(state.repository.get_session_logs, session_id)
    return logs.model_dump(mode="json")


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> dict[str, Any]:
    state = get_state(request)
    run = await asyncio.to_thread(state.repository.get_run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"运行记录不存在: {run_id}")
    return run.model_dump(mode="json")


@router.get("/sessions")
async def list_sessions(request: Request, limit: int = 50) -> list[dict[str, Any]]:
    state = get_state(request)
    sessions = await asyncio.to_thread(
        state.repository.list_sessions, max(1, min(int(limit), 200))
    )
    return [s.model_dump(mode="json") for s in sessions]


@router.get("/sessions/{session_id}")
async def get_session_detail(session_id: str, request: Request) -> dict[str, Any]:
    state = get_state(request)
    session = await asyncio.to_thread(state.repository.get_session, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"会话不存在: {session_id}")
    messages = await asyncio.to_thread(state.repository.get_messages, session_id)
    logs = await asyncio.to_thread(state.repository.get_session_logs, session_id)
    return {
        "session": session.model_dump(mode="json"),
        "messages": [m.model_dump(mode="json") for m in messages],
        "logs": logs.model_dump(mode="json"),
    }