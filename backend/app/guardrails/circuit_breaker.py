"""超时重试与工具级熔断器（docs/02 §7.5）。

- 瞬态失败（timeout / execution_error）指数退避重试：0.5s -> 1.0s -> 2.0s，最多 3 次尝试；
- 安全拦截（security_blocked）与参数校验错误（validation_error）不盲目重试；
- 同一 run_id 内同一工具连续失败 3 次即打开熔断（返回 circuit_open），并给出备用工具建议。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

RETRYABLE_ERROR_TYPES: frozenset[str] = frozenset({"timeout", "execution_error"})

FALLBACK_HINTS: dict[str, str] = {
    "sql_query": "sql_query 连续失败已触发熔断：请检查 SQL 后改用 pandas_stats 对数据集进行统计计算。",
    "pandas_stats": "pandas_stats 连续失败已触发熔断：请简化统计代码，或改用 sql_query 完成查询。",
    "chart_generator": "chart_generator 连续失败已触发熔断：请先用 sql_query / pandas_stats 获取数据，确认数据无误后再绘图。",
    "csv_profiler": "csv_profiler 连续失败已触发熔断：请直接使用已提供的数据集画像信息继续分析。",
    "decimal_calculator": "decimal_calculator 连续失败已触发熔断：请检查运算参数（除数不能为 0）。",
    "data_export": "data_export 连续失败已触发熔断：请勿重复尝试全量导出，改用聚合统计回答用户。",
}


def retryable(error_type: str | None) -> bool:
    return error_type in RETRYABLE_ERROR_TYPES


@dataclass
class RetryPolicy:
    """指数退避策略：第 1 次重试等待 base_delay，第 2 次 base_delay * backoff_factor ..."""

    max_attempts: int = 3
    base_delay: float = 0.5
    backoff_factor: float = 2.0
    max_delay: float = 8.0

    def delay_for_retry(self, retry_index: int) -> float:
        delay = self.base_delay * (self.backoff_factor**retry_index)
        return min(delay, self.max_delay)


async def with_retry(
    func: Callable[[], Awaitable[Any]],
    policy: RetryPolicy | None = None,
    should_retry: Callable[[Any], bool] | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> Any:
    """按 RetryPolicy 重试异步调用；should_retry 返回 False 时立即返回结果。"""
    policy = policy or RetryPolicy()
    attempts = max(1, policy.max_attempts)
    last_result: Any = None
    for attempt_index in range(attempts):
        try:
            result = await func()
        except Exception as exc:  # noqa: BLE001
            last_result = exc
            if attempt_index >= attempts - 1:
                raise
            await sleep(policy.delay_for_retry(attempt_index))
            continue

        last_result = result
        if should_retry is not None and not should_retry(result):
            return result
        if attempt_index >= attempts - 1:
            return result
        await sleep(policy.delay_for_retry(attempt_index))
    return last_result


class CircuitBreaker:
    """单个 (run_id, tool_name) 的连续失败熔断器。"""

    def __init__(self, failure_threshold: int = 3) -> None:
        self.failure_threshold = failure_threshold
        self.consecutive_failures = 0
        self.opened = False

    def allow(self) -> bool:
        return not self.opened

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened = False

    def record_failure(self) -> bool:
        """记录一次失败；返回熔断器是否处于打开状态。"""
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.opened = True
        return self.opened

    def reset(self) -> None:
        self.consecutive_failures = 0
        self.opened = False


class CircuitBreakerRegistry:
    """按 (run_id, tool_name) 维度维护熔断状态。"""

    def __init__(self, failure_threshold: int = 3) -> None:
        self.failure_threshold = failure_threshold
        self._breakers: dict[tuple[str, str], CircuitBreaker] = {}

    def _key(self, run_id: str, tool_name: str) -> tuple[str, str]:
        return (run_id or "default", tool_name)

    def get(self, run_id: str, tool_name: str) -> CircuitBreaker:
        key = self._key(run_id, tool_name)
        if key not in self._breakers:
            self._breakers[key] = CircuitBreaker(self.failure_threshold)
        return self._breakers[key]

    def allow(self, run_id: str, tool_name: str) -> bool:
        return self.get(run_id, tool_name).allow()

    def record_success(self, run_id: str, tool_name: str) -> None:
        self.get(run_id, tool_name).record_success()

    def record_failure(self, run_id: str, tool_name: str) -> bool:
        return self.get(run_id, tool_name).record_failure()

    def is_open(self, run_id: str, tool_name: str) -> bool:
        return not self.allow(run_id, tool_name)

    def failure_count(self, run_id: str, tool_name: str) -> int:
        return self.get(run_id, tool_name).consecutive_failures

    def reset(self, run_id: str | None = None, tool_name: str | None = None) -> None:
        if run_id is None and tool_name is None:
            self._breakers.clear()
            return
        for key in list(self._breakers.keys()):
            keep_run = run_id is not None and key[0] != run_id
            keep_tool = tool_name is not None and key[1] != tool_name
            if not keep_run and not keep_tool:
                self._breakers.pop(key, None)


def fallback_hint(tool_name: str) -> str:
    return FALLBACK_HINTS.get(
        tool_name,
        f"{tool_name} 连续失败已触发熔断：请停止重复调用该工具，改用其他可用工具完成分析。",
    )