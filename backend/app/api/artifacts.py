"""图表产物访问接口（仅允许访问 artifacts 白名单目录内的 PNG 文件）。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.api.state import get_state
from app.guardrails.errors import PathSecurityError
from app.guardrails.path_guard import resolve_under

router = APIRouter(prefix="/api", tags=["artifacts"])


@router.get("/artifacts/{filename}")
async def get_artifact(filename: str, request: Request) -> FileResponse:
    state = get_state(request)
    try:
        target = resolve_under(state.settings.artifacts_dir, filename)
    except PathSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".svg"}:
        raise HTTPException(status_code=400, detail="仅允许访问图片产物")
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"产物不存在: {filename}")
    media_type = "image/png"
    if target.suffix.lower() in {".jpg", ".jpeg"}:
        media_type = "image/jpeg"
    elif target.suffix.lower() == ".svg":
        media_type = "image/svg+xml"
    return FileResponse(path=target, media_type=media_type, filename=target.name)