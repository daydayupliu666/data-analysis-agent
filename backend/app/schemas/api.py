"""REST 与 SSE 接口契约（前后端共享字段）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.report import AnalysisReport


class ChatRequest(BaseModel):
    session_id: str | None = None
    dataset_id: str
    message: str = Field(min_length=1)
    force_mode: Literal["auto", "react", "plan_and_execute"] = "auto"


class SSEEvent(BaseModel):
    event: str
    run_id: str
    timestamp: str
    payload: dict[str, Any] = Field(default_factory=dict)


class HitlRespondRequest(BaseModel):
    approved: bool
    comment: str | None = None


class HitlApprovalOut(BaseModel):
    approval_id: str
    run_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    status: str = "pending"
    comment: str | None = None
    created_at: str | None = None
    resolved_at: str | None = None


class RunStepOut(BaseModel):
    id: int | None = None
    run_id: str
    step_index: int = 0
    step_type: str
    tool_name: str | None = None
    input: Any = None
    output: Any = None
    ok: bool = True
    duration_ms: int = 0
    created_at: str | None = None


class RunDetail(BaseModel):
    run_id: str
    session_id: str
    dataset_id: str | None = None
    user_query: str = ""
    route_mode: str | None = None
    route_reason: str | None = None
    status: str = "running"
    step_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_cny: float = 0.0
    duration_ms: int = 0
    chroma_degraded: bool = False
    report: AnalysisReport | None = None
    steps: list[RunStepOut] = Field(default_factory=list)
    hitl_approvals: list[HitlApprovalOut] = Field(default_factory=list)
    created_at: str | None = None


class SessionLogsResponse(BaseModel):
    session_id: str
    total_tokens: int = 0
    total_cost_cny: float = 0.0
    runs: list[RunDetail] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    sqlite_ok: bool
    chroma_ok: bool
    chroma_degraded: bool
    llm_mode: str
    version: str = "0.1.0"


class SessionInfo(BaseModel):
    session_id: str
    dataset_id: str | None = None
    title: str | None = None
    summary_text: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class MessageOut(BaseModel):
    id: int | None = None
    session_id: str
    run_id: str | None = None
    role: str
    content: str
    token_estimate: int = 0
    is_compressed: bool = False
    created_at: str | None = None