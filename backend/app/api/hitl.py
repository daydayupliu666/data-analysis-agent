"""HITL 人工审批接口：POST /api/hitl/{approval_id}/respond 与审批记录查询。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.api.state import get_state
from app.schemas.api import HitlRespondRequest

router = APIRouter(prefix="/api", tags=["hitl"])


@router.post("/hitl/{approval_id}/respond")
async def respond_hitl(
    approval_id: str, req: HitlRespondRequest, request: Request
) -> dict[str, Any]:
    state = get_state(request)
    try:
        record = state.hitl_manager.respond(approval_id, req.approved, req.comment)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"审批记录不存在: {approval_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        await asyncio.to_thread(
            state.repository.update_hitl_approval,
            approval_id,
            status=record.status,
            comment=record.comment,
            resolved_at=record.resolved_at,
        )
    except Exception:  # noqa: BLE001 - SQLite 记录失败不影响审批唤醒
        pass
    return {
        "status": "recorded",
        "approval_id": approval_id,
        "approved": bool(req.approved),
        "decision": record.status,
    }


@router.get("/hitl/{approval_id}")
async def get_hitl(approval_id: str, request: Request) -> dict[str, Any]:
    state = get_state(request)
    record = state.hitl_manager.get_record(approval_id)
    if record is not None:
        return {
            "approval_id": record.approval_id,
            "run_id": record.run_id,
            "tool_name": record.tool_name,
            "arguments": record.arguments,
            "reason": record.reason,
            "risk_level": record.risk_level,
            "status": record.status,
            "comment": record.comment,
            "created_at": record.created_at,
            "resolved_at": record.resolved_at,
        }
    stored = await asyncio.to_thread(state.repository.get_hitl_approval, approval_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"审批记录不存在: {approval_id}")
    return stored.model_dump(mode="json")