"""工作记忆（Working Memory）：内存态，绑定单次 run_id。

保存当前任务目标、ExecutionPlan、已调用工具、本地证据（DataFrame 摘要 / SQL 结果表 / 图表路径）、
当前步数与累计 Token。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.schemas.agent import ExecutionPlan


@dataclass
class WorkingMemory:
    run_id: str
    objective: str = ""
    dataset_id: str | None = None
    table_name: str | None = None
    plan: ExecutionPlan | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    evidence_map: dict[str, dict[str, Any]] = field(default_factory=dict)
    observations: list[dict[str, Any]] = field(default_factory=list)
    step_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    replan_count: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def set_plan(self, plan: ExecutionPlan) -> None:
        self.plan = plan

    def record_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.prompt_tokens += int(prompt_tokens)
        self.completion_tokens += int(completion_tokens)

    def increment_step(self) -> int:
        self.step_count += 1
        return self.step_count

    def add_tool_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ok: bool,
        evidence_id: str | None = None,
        summary: str = "",
        error_type: str | None = None,
    ) -> None:
        self.tool_calls.append(
            {
                "tool_name": tool_name,
                "arguments": arguments,
                "ok": ok,
                "evidence_id": evidence_id,
                "summary": summary,
                "error_type": error_type,
            }
        )

    def add_evidence(self, evidence_id: str, payload: dict[str, Any]) -> None:
        """登记本地计算证据：{"type": "table"|"chart", ...}"""
        item = dict(payload)
        item["evidence_id"] = evidence_id
        self.evidence_map[evidence_id] = item

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        return self.evidence_map.get(evidence_id)

    def add_observation(self, observation: dict[str, Any]) -> None:
        self.observations.append(observation)

    def evidence_ids(self) -> list[str]:
        return list(self.evidence_map.keys())

    def table_evidences(self) -> list[dict[str, Any]]:
        return [e for e in self.evidence_map.values() if e.get("type") == "table"]

    def chart_evidences(self) -> list[dict[str, Any]]:
        return [e for e in self.evidence_map.values() if e.get("type") == "chart"]

    def summary_for_prompt(self, max_chars: int = 1200) -> str:
        """压缩为供 LLM 参考的本地证据摘要文本。"""
        lines: list[str] = []
        for call in self.tool_calls[-8:]:
            status = "OK" if call["ok"] else f"FAILED({call.get('error_type')})"
            lines.append(
                f"- {call['tool_name']} [{status}] evidence={call.get('evidence_id')}: {call.get('summary', '')[:160]}"
            )
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[-max_chars:]
        return text