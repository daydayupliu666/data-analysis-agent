"""LLM 客户端层：OpenAI 兼容客户端（默认对接阿里百炼 Qwen-Max）与离线 MockLLMClient。"""

from app.llm.base import BaseLLMClient, LLMClientError
from app.llm.client import OpenAICompatibleLLMClient, create_llm_client
from app.llm.mock_llm import MockLLMClient

__all__ = [
    "BaseLLMClient",
    "LLMClientError",
    "MockLLMClient",
    "OpenAICompatibleLLMClient",
    "create_llm_client",
]