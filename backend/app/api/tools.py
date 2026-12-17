"""工具元数据与 JSON Schema 查询接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.api.state import get_state

router = APIRouter(prefix="/api", tags=["tools"])


@router.get("/tools")
async def list_tools(request: Request) -> list[dict[str, Any]]:
    state = get_state(request)
    return [meta.model_dump(mode="json") for meta in state.registry.list_metadata()]


@router.get("/tools/{tool_name}")
async def get_tool(tool_name: str, request: Request) -> dict[str, Any]:
    state = get_state(request)
    tool = state.registry.get(tool_name)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"工具不存在: {tool_name}")
    return tool.metadata().model_dump(mode="json")