"""LLM 客户端抽象基类与统一异常定义。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.schemas.llm import LLMResponse


class LLMClientError(RuntimeError):
    """LLM 调用失败（网络、鉴权、限流、返回格式异常等）。"""


class BaseLLMClient(ABC):
    """所有 LLM 客户端（OpenAI 兼容 / Mock）的统一接口。"""

    model_name: str = "base"

    @abstractmethod
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        task: str = "chat",
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        """执行一次补全。

        Args:
            messages: OpenAI 兼容的 chat messages（role/content）。
            task: 内部任务类型：chat / react_decision / plan / replan / report /
                summarize / memory_extract / judge。
            metadata: 结构化上下文（MockLLMClient 依赖它做确定性决策；真实 LLM 可忽略）。
            temperature: 可选覆盖默认温度。
        """

    async def aclose(self) -> None:
        """释放底层连接资源（默认无操作）。"""
        return None