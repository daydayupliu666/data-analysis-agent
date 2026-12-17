"""短期记忆（Short-term Memory）：绑定 session_id，滑动窗口 + 超阈值自动摘要压缩。

- 默认滑动窗口 N=6 轮（每轮 user + assistant 两条消息）；
- 当未压缩历史消息估算 Token 超过阈值（默认 3000）时，调用 LLM 将较早消息压缩为
  结构化 session_summary（<= 400 字），标记旧消息 is_compressed=1 并记录 tokens_saved。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.schemas.api import MessageOut
from app.schemas.llm import LLMUsage
from app.storage.repository import Repository, estimate_tokens


@dataclass
class CompressionResult:
    summary_text: str
    compressed_message_ids: list[int] = field(default_factory=list)
    tokens_before: int = 0
    tokens_after: int = 0
    tokens_saved: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)


def _fallback_summary(previous_summary: str | None, old_messages: list[MessageOut]) -> str:
    """无 LLM 时的确定性摘要（纯规则）。"""
    parts: list[str] = []
    if previous_summary:
        parts.append(previous_summary.strip())
    user_texts = [m.content.strip().replace("\n", " ") for m in old_messages if m.role == "user"]
    assistant_texts = [
        m.content.strip().replace("\n", " ") for m in old_messages if m.role == "assistant"
    ]
    if user_texts:
        parts.append("用户历史问题：" + "；".join(t[:60] for t in user_texts[-4:]))
    if assistant_texts:
        parts.append("历史结论要点：" + "；".join(t[:80] for t in assistant_texts[-4:]))
    text = " | ".join(parts) or "（暂无历史摘要）"
    return text[:400]


class ShortTermMemory:
    """会话级短期记忆：持久化于 SQLite messages/sessions 表，内存中维护最近窗口。"""

    def __init__(
        self,
        session_id: str,
        repository: Repository,
        llm_client: Any | None = None,
        *,
        window_size: int = 6,
        token_threshold: int = 3000,
        keep_recent_rounds: int = 2,
    ) -> None:
        self.session_id = session_id
        self.repository = repository
        self.llm_client = llm_client
        self.window_size = max(1, int(window_size))
        self.token_threshold = int(token_threshold)
        self.keep_recent_rounds = max(1, int(keep_recent_rounds))
        self.last_compression: CompressionResult | None = None

    # ------------------------------------------------------------------ 读写
    def add_message(
        self,
        role: str,
        content: str,
        *,
        run_id: str | None = None,
        token_estimate: int | None = None,
    ) -> MessageOut:
        # 确保会话行存在，摘要压缩才能回写到 sessions.summary_text
        self.repository.ensure_session(self.session_id)
        return self.repository.add_message(
            self.session_id,
            role,
            content,
            run_id=run_id,
            token_estimate=token_estimate,
        )

    @property
    def window_messages(self) -> int:
        """滑动窗口允许保留的完整消息条数（N 轮 × 2 条）。"""
        return self.window_size * 2

    def get_recent_messages(self, include_compressed: bool = False) -> list[MessageOut]:
        messages = self.repository.get_messages(self.session_id, include_compressed=include_compressed)
        if include_compressed:
            return messages
        return [m for m in messages if not m.is_compressed]

    def get_window_messages(self) -> list[MessageOut]:
        """滑动窗口：返回最近 N 轮未压缩消息。"""
        recent = self.get_recent_messages(include_compressed=False)
        return recent[-self.window_messages :]

    def get_summary(self) -> str | None:
        session = self.repository.get_session(self.session_id)
        return session.summary_text if session else None

    def estimate_tokens(self, messages: list[MessageOut] | None = None) -> int:
        msgs = messages if messages is not None else self.get_recent_messages(False)
        total = sum(m.token_estimate for m in msgs)
        summary = self.get_summary()
        if summary:
            total += estimate_tokens(summary)
        return total

    def needs_compression(self) -> bool:
        return self.estimate_tokens() > self.token_threshold

    def build_context_messages(self) -> list[dict[str, str]]:
        """构造注入 LLM 的会话上下文：远端摘要（system）+ 最近窗口消息。"""
        context: list[dict[str, str]] = []
        summary = self.get_summary()
        if summary:
            context.append(
                {"role": "system", "content": f"以下是本会话早期对话的压缩摘要，请结合它理解上下文：\n{summary}"}
            )
        for m in self.get_window_messages():
            if m.role in ("user", "assistant"):
                context.append({"role": m.role, "content": m.content})
        return context

    # ------------------------------------------------------------------ 摘要压缩
    async def maybe_compress(self) -> CompressionResult | None:
        """超过 Token 阈值时触发摘要压缩；未超阈值返回 None。"""
        history = self.get_recent_messages(include_compressed=False)
        tokens_before = self.estimate_tokens(history)
        if tokens_before <= self.token_threshold:
            return None

        keep_last = self.keep_recent_rounds * 2
        if len(history) > keep_last:
            old_messages = history[:-keep_last]
            remaining = history[-keep_last:]
        else:
            # 消息条数本身不多但单条内容过长：压缩最早的一半
            cut = max(1, len(history) // 2)
            old_messages = history[:cut]
            remaining = history[cut:]

        if not old_messages:
            return None

        previous_summary = self.get_summary()
        summary_text = ""
        usage = LLMUsage()

        if self.llm_client is not None:
            try:
                conversation_text = "\n".join(
                    f"{'用户' if m.role == 'user' else '助手'}: {m.content[:400]}"
                    for m in old_messages
                )
                prompt = (
                    "请将以下早期对话压缩为不超过 400 字的结构化摘要，保留用户的分析目标、"
                    "关键数据结论与偏好设置：\n\n"
                    + (f"【已有摘要】{previous_summary}\n\n" if previous_summary else "")
                    + conversation_text
                )
                response = await self.llm_client.complete(
                    [{"role": "user", "content": prompt}],
                    task="summarize",
                    metadata={
                        "session_id": self.session_id,
                        "old_messages": [
                            {"role": m.role, "content": m.content} for m in old_messages
                        ],
                        "previous_summary": previous_summary,
                    },
                )
                summary_text = (response.content or "").strip()[:400]
                usage = response.usage
            except Exception:  # noqa: BLE001 - LLM 异常时退化为规则摘要
                summary_text = ""

        if not summary_text:
            summary_text = _fallback_summary(previous_summary, old_messages)

        message_ids = [m.id for m in old_messages if m.id is not None]
        self.repository.compress_messages(self.session_id, message_ids, summary_text)

        tokens_after = estimate_tokens(summary_text) + sum(m.token_estimate for m in remaining)
        tokens_saved = max(0, tokens_before - tokens_after)
        result = CompressionResult(
            summary_text=summary_text,
            compressed_message_ids=message_ids,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            tokens_saved=tokens_saved,
            usage=usage,
        )
        self.last_compression = result
        return result