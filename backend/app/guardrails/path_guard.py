"""路径白名单护栏（docs/02 §7.3）：所有路径经 Path.resolve() 规范化后校验必须位于允许根目录内。"""

from __future__ import annotations

import re
from pathlib import Path

from app.guardrails.errors import PathSecurityError

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+")


def is_within(candidate: Path, allowed_root: Path) -> bool:
    try:
        return candidate.resolve().is_relative_to(allowed_root.resolve())
    except (ValueError, OSError):
        return False


def resolve_under(allowed_root: Path | str, target: Path | str) -> Path:
    """将 target 解析为绝对路径，并校验其位于 allowed_root 内；越界抛出 PathSecurityError。"""
    root = Path(allowed_root).resolve()
    raw = str(target)
    if "\x00" in raw:
        raise PathSecurityError(
            "路径包含非法空字节",
            repair_hint="请提供位于允许目录内的合法相对路径。",
        )
    p = Path(raw)
    if p.is_absolute():
        candidate = p.resolve()
    else:
        candidate = (root / p).resolve()

    try:
        allowed = candidate.is_relative_to(root)
    except (ValueError, OSError):
        allowed = False
    if not allowed:
        raise PathSecurityError(
            f"路径越界被拦截: {raw}",
            repair_hint=f"仅允许访问工作目录白名单内的路径（{root.name}/ 下）。",
        )
    return candidate


def sanitize_filename(name: str, default: str = "output", max_length: int = 80) -> str:
    """清洗为单层安全文件名（不含目录分隔符与 ..）。"""
    base = Path(str(name).replace("\\", "/")).name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._ ")
    if not cleaned:
        cleaned = default
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length]
    return cleaned