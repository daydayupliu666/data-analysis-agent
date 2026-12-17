"""LLM 客户端工厂：OpenAI 兼容协议（默认对接阿里百炼 Qwen-Max）+ 离线 MockLLMClient。"""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.llm.base import BaseLLMClient, LLMClientError
from app.schemas.llm import LLMResponse, LLMUsage
from app.storage.repository import estimate_tokens

_PLACEHOLDER_KEYS = {"", "your_dashscope_api_key_here", "sk-xxx", "changeme", "none"}


class OpenAICompatibleLLMClient(BaseLLMClient):
    """基于 openai Python SDK 的 OpenAI 兼容协议客户端（AsyncOpenAI）。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.1,
        timeout: float = 60.0,
        max_retries: int = 1,
    ) -> None:
        key = (api_key or "").strip()
        if key.lower() in _PLACEHOLDER_KEYS:
            raise LLMClientError(
                "LLM_MODE=openai 需要有效的 LLM_API_KEY：请在 .env 中配置 DashScope API Key"
                "（或切回 LLM_MODE=mock 使用离线 Mock 模式）。"
            )
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - 依赖缺失时给出明确提示
            raise LLMClientError("未安装 openai SDK，请先执行 pip install -r backend/requirements.txt") from exc

        self._client = AsyncOpenAI(
            api_key=key,
            base_url=base_url or None,
            timeout=timeout,
            max_retries=max_retries,
        )
        self.model_name = model
        self.base_url = base_url
        self.temperature = temperature

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        task: str = "chat",
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        try:
            resp = await self._client.chat.completions.create(
                model=self.model_name,
                messages=messages,  # type: ignore[arg-type]
                temperature=self.temperature if temperature is None else temperature,
            )
        except Exception as exc:  # noqa: BLE001
            raise LLMClientError(f"LLM 调用失败（task={task}）: {type(exc).__name__}: {exc}") from exc

        content = ""
        if getattr(resp, "choices", None):
            message = resp.choices[0].message
            content = (message.content if message is not None else None) or ""

        usage_obj = getattr(resp, "usage", None)
        prompt_tokens = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage_obj, "total_tokens", 0) or 0)
        if total_tokens == 0:
            prompt_tokens = prompt_tokens or sum(
                estimate_tokens(str(m.get("content", ""))) for m in messages
            )
            completion_tokens = completion_tokens or estimate_tokens(content)
            total_tokens = prompt_tokens + completion_tokens

        return LLMResponse(
            content=content.strip(),
            usage=LLMUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                model=self.model_name,
            ),
        )

    async def aclose(self) -> None:
        try:
            await self._client.close()
        except Exception:  # noqa: BLE001
            pass


def create_llm_client(settings: Settings) -> BaseLLMClient:
    """按 settings.llm_mode 创建 LLM 客户端。"""
    if settings.llm_mode == "mock":
        from app.llm.mock_llm import MockLLMClient

        return MockLLMClient()
    return OpenAICompatibleLLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    )


# 延迟导入避免循环依赖，同时方便调用方 from app.llm.client import MockLLMClient
from app.llm.mock_llm import MockLLMClient  # noqa: E402

__all__ = [
    "BaseLLMClient",
    "LLMClientError",
    "MockLLMClient",
    "OpenAICompatibleLLMClient",
    "create_llm_client",
]