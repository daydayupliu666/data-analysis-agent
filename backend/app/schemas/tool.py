"""工具注册与参数自愈契约（docs/02_ARCHITECTURE_AND_CONTRACTS.md §4.2）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolMetadata(BaseModel):
    name: str
    version: str = "1.0.0"
    description: str
    when_to_use: str
    when_not_to_use: str
    risk_level: Literal["low", "medium", "high"] = "low"
    is_blocking: bool = True
    timeout_sec: float = 15.0
    json_schema: dict[str, Any]


class ToolOutcome(BaseModel):
    ok: bool
    tool_name: str
    evidence_id: str | None = None
    data: Any = None
    summary: str = ""
    error_type: Literal[
        "validation_error",
        "security_blocked",
        "timeout",
        "execution_error",
        "circuit_open",
        "hitl_rejected",
    ] | None = None
    error_message: str | None = None
    repair_hint: str | None = None
    duration_ms: int = 0
    artifact_paths: list[str] = Field(default_factory=list)