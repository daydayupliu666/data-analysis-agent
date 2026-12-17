"""路由与规划契约（docs/02_ARCHITECTURE_AND_CONTRACTS.md §4.1）及 Agent 内部结构化输出模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RouteDecision(BaseModel):
    mode: Literal["react", "plan_and_execute"]
    complexity_score: float = Field(ge=0.0, le=1.0)
    matched_rules: list[str] = Field(default_factory=list)
    reason: str
    max_steps: int = Field(ge=1, le=12)


class PlanStep(BaseModel):
    step_id: int
    title: str
    goal: str
    suggested_tool: str | None = None
    status: Literal["pending", "running", "completed", "failed", "skipped"] = "pending"
    result_summary: str | None = None


class ExecutionPlan(BaseModel):
    plan_version: int = 1
    objective: str
    steps: list[PlanStep]
    replan_reason: str | None = None


# ---------------------------------------------------------------------------
# Agent / LLM 结构化决策契约（供 LLM 输出 JSON 解析与 MockLLM 复用）
# ---------------------------------------------------------------------------


class AgentDecision(BaseModel):
    """ReAct 单步决策：要么调用一个工具，要么给出最终回答。"""

    thought: str = ""
    action: str | None = None  # 工具名；None 表示最终回答
    action_input: dict[str, Any] = Field(default_factory=dict)
    final_answer: str | None = None


class PlanDraftStep(BaseModel):
    title: str
    goal: str
    suggested_tool: str | None = None


class PlanDraft(BaseModel):
    """规划器起草的结构化计划（由执行器转为 ExecutionPlan）。"""

    objective: str | None = None
    steps: list[PlanDraftStep]
    replan_reason: str | None = None


class FindingDraft(BaseModel):
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)


class ReportDraft(BaseModel):
    """LLM 仅撰写文字部分，表格与图表由后端从本地证据装配。"""

    summary: str
    findings: list[FindingDraft] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)