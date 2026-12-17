"""单次 run 的运行时上下文 RunContext（绑定 run_id，供 ReAct / Plan 执行器共享）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.config import Settings
from app.llm.base import BaseLLMClient
from app.memory.long_term import LongTermMemory
from app.memory.short_term import ShortTermMemory
from app.memory.working import WorkingMemory
from app.schemas.agent import RouteDecision
from app.storage.repository import Repository
from app.tools.registry import ToolRegistry

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class RunContext:
    run_id: str
    session_id: str
    dataset_id: str | None
    user_query: str
    table_name: str | None
    settings: Settings
    llm: BaseLLMClient
    registry: ToolRegistry
    repository: Repository
    working: WorkingMemory
    short_term: ShortTermMemory
    long_term: LongTermMemory | None
    route: RouteDecision
    emit: EmitFn
    columns: list[dict[str, Any]] = field(default_factory=list)
    dataset_profile: dict[str, Any] = field(default_factory=dict)
    context_messages: list[dict[str, str]] = field(default_factory=list)
    long_term_snippets: list[str] = field(default_factory=list)
    previous_charts: list[dict[str, Any]] = field(default_factory=list)
    step_limit: int = 4
    tool_desc_mode: str = "full"
    step_answers: list[str] = field(default_factory=list)
    _step_index: int = 0

    def next_step_index(self) -> int:
        self._step_index += 1
        return self._step_index

    def meta(self, **extra: Any) -> dict[str, Any]:
        """构造传给 LLMClient.complete(metadata=...) 的决策元数据。

        MockLLMClient 依赖该元数据做出确定性决策；真实 LLM 走 messages 文本。
        """
        base: dict[str, Any] = {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "dataset_id": self.dataset_id,
            "query": self.user_query,
            "table_name": self.table_name,
            "columns": self.columns,
            "dataset_profile": self.dataset_profile,
            "long_term_snippets": self.long_term_snippets,
            "previous_charts": self.previous_charts,
            "route_mode": self.route.mode,
            "max_steps": self.step_limit,
            "step_count": self.working.step_count,
            "history": self.working.observations,
        }
        base.update(extra)
        return base