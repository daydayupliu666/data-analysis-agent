"""可插拔工具注册表（docs/02 §3、§4.2、§7）。

核心能力：
- BaseTool 基类 + @tool_register 装饰器（写一个带装饰器的函数即可接入）；
- Pydantic Input Model 自动导出 JSON Schema，附带 when_to_use / when_not_to_use / risk_level；
- 参数校验失败封装为 ToolOutcome(ok=False, error_type="validation_error", repair_hint=...) 回传模型自修正；
- is_blocking 工具通过 ThreadPoolExecutor + asyncio.wait_for 卸载执行（防阻塞事件循环 + 跨平台超时）；
- 集成 HITL 人工审批、指数退避重试、连续失败熔断。
"""

from __future__ import annotations

import asyncio
import inspect
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Awaitable, Callable, Literal, get_type_hints
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, ValidationError

from app.config import Settings, get_settings
from app.guardrails.circuit_breaker import (
    CircuitBreakerRegistry,
    RetryPolicy,
    fallback_hint,
    retryable,
    with_retry,
)
from app.guardrails.errors import GuardrailError
from app.guardrails.hitl import (
    HitlManager,
    default_hitl_manager,
    evaluate_hitl_risk,
)
from app.schemas.tool import ToolMetadata, ToolOutcome

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]


class ToolInput(BaseModel):
    """所有工具入参模型的基类：默认拒绝未声明字段，便于参数自愈。"""

    model_config = ConfigDict(extra="forbid")


@dataclass
class ToolContext:
    """单次工具调用上下文：绑定 run_id、数据集与运行时配置。"""

    run_id: str = "run_local"
    settings: Settings = field(default_factory=get_settings)
    dataset_id: str | None = None
    table_name: str | None = None
    emit: EmitFn | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class BaseTool(ABC):
    """工具基类：声明元数据与输入模型，实现 run()（阻塞）或 arun()（协程）。"""

    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    when_to_use: str = ""
    when_not_to_use: str = ""
    risk_level: Literal["low", "medium", "high"] = "low"
    is_blocking: bool = True
    timeout_sec: float = 15.0
    requires_hitl: bool = False
    input_model: type[BaseModel] = ToolInput

    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=self.name,
            version=self.version,
            description=self.description,
            when_to_use=self.when_to_use,
            when_not_to_use=self.when_not_to_use,
            risk_level=self.risk_level,
            is_blocking=self.is_blocking,
            timeout_sec=self.timeout_sec,
            json_schema=self.input_model.model_json_schema(),
        )

    @abstractmethod
    def run(self, params: Any, context: ToolContext) -> ToolOutcome:
        """同步执行主体。"""

    async def arun(self, params: Any, context: ToolContext) -> ToolOutcome:
        """异步入口：默认在事件循环中直接调用 run（仅非阻塞工具使用）。"""
        return self.run(params, context)


def _coerce_outcome(result: Any, tool_name: str) -> ToolOutcome:
    if isinstance(result, ToolOutcome):
        if not result.tool_name:
            result.tool_name = tool_name
        return result
    return ToolOutcome(ok=True, tool_name=tool_name, data=result, summary=f"{tool_name} 执行成功")


def _infer_input_model(func: Callable[..., Any]) -> type[BaseModel]:
    sig = inspect.signature(func)
    for param in sig.parameters.values():
        ann = param.annotation
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            return ann
        if isinstance(ann, str):
            try:
                resolved = get_type_hints(func).get(param.name)
            except Exception:  # noqa: BLE001
                resolved = None
            if isinstance(resolved, type) and issubclass(resolved, BaseModel):
                return resolved
    raise TypeError(
        f"无法从函数 {getattr(func, '__name__', func)} 的签名推断 Pydantic Input Model，"
        "请为第一个参数标注 BaseModel 子类或显式传入 input_model=..."
    )


class FunctionTool(BaseTool):
    """把普通函数（同步或 async）包装成符合 BaseTool 契约的可插拔工具。"""

    def __init__(
        self,
        func: Callable[..., Any],
        *,
        name: str,
        description: str,
        when_to_use: str,
        when_not_to_use: str,
        risk_level: Literal["low", "medium", "high"] = "low",
        is_blocking: bool = True,
        timeout_sec: float = 15.0,
        version: str = "1.0.0",
        requires_hitl: bool = False,
        input_model: type[BaseModel] | None = None,
    ) -> None:
        self.func = func
        self.name = name
        self.version = version
        self.description = description
        self.when_to_use = when_to_use
        self.when_not_to_use = when_not_to_use
        self.risk_level = risk_level
        self.timeout_sec = float(timeout_sec)
        self.requires_hitl = requires_hitl
        if inspect.iscoroutinefunction(func):
            # 协程函数天然非阻塞：直接在事件循环执行
            self.is_blocking = False
        else:
            self.is_blocking = is_blocking
        self.input_model = input_model or _infer_input_model(func)

    def run(self, params: Any, context: ToolContext) -> ToolOutcome:
        result = self.func(params, context)
        if inspect.isawaitable(result):  # pragma: no cover - 防御性检查
            raise RuntimeError("async 工具不能被同步调用，请设置 is_blocking=False")
        return _coerce_outcome(result, self.name)

    async def arun(self, params: Any, context: ToolContext) -> ToolOutcome:
        result = self.func(params, context)
        if inspect.isawaitable(result):
            result = await result
        return _coerce_outcome(result, self.name)


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ())) or "(root)"
        parts.append(f"{loc}: {err.get('msg', 'invalid value')}")
    return "; ".join(parts)


def _build_repair_hint(exc: ValidationError, input_model: type[BaseModel]) -> str:
    schema = input_model.model_json_schema()
    required = schema.get("required", [])
    hint_parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ())) or "(root)"
        msg = err.get("msg", "invalid value")
        hint_parts.append(f"字段 `{loc}`: {msg}")
    hint = "参数校验失败，请按字段要求修正参数后重试 -> " + "；".join(hint_parts)
    if required:
        hint += f"。必填字段: {required}"
    properties = schema.get("properties", {})
    allowed = list(properties.keys())
    if allowed:
        hint += f"；可用字段: {allowed}"
    return hint


class ToolRegistry:
    """工具注册与执行中枢。"""

    def __init__(
        self,
        *,
        executor: ThreadPoolExecutor | None = None,
        hitl_manager: HitlManager | None = None,
        breaker_registry: CircuitBreakerRegistry | None = None,
        retry_policy: RetryPolicy | None = None,
        failure_threshold: int = 3,
        event_emitter: EmitFn | None = None,
    ) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._executor = executor or ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="agent_tool_"
        )
        self.hitl_manager = hitl_manager
        self.breakers = breaker_registry or CircuitBreakerRegistry(failure_threshold)
        self.retry_policy = retry_policy or RetryPolicy()
        self.event_emitter = event_emitter

    # ------------------------------------------------------------------ 注册
    def register(self, tool: BaseTool) -> BaseTool:
        if not tool.name:
            raise ValueError("工具必须声明 name")
        if not (isinstance(tool.input_model, type) and issubclass(tool.input_model, BaseModel)):
            raise TypeError(f"工具 {tool.name} 的 input_model 必须是 Pydantic BaseModel 子类")
        self._tools[tool.name] = tool
        return tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def clear(self) -> None:
        self._tools.clear()

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    @property
    def tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def list_metadata(self) -> list[ToolMetadata]:
        return [self._tools[name].metadata() for name in sorted(self._tools.keys())]

    def get_metadata(self, name: str) -> ToolMetadata | None:
        tool = self._tools.get(name)
        return tool.metadata() if tool else None

    def all_tools(self) -> dict[str, BaseTool]:
        return dict(self._tools)

    def close(self) -> None:
        self._executor.shutdown(wait=False)

    # ------------------------------------------------------------------ 执行
    def _hitl(self) -> HitlManager:
        return self.hitl_manager or default_hitl_manager

    async def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        context: ToolContext | None = None,
        *,
        emit: EmitFn | None = None,
        timeout_sec: float | None = None,
        max_attempts: int | None = None,
    ) -> ToolOutcome:
        """统一执行入口：熔断检查 -> 参数校验 -> HITL -> 卸载执行(重试) -> 证据/熔断记账。"""
        started = time.perf_counter()
        arguments = dict(arguments or {})
        context = context or ToolContext()
        emit = emit or context.emit or self.event_emitter

        def _elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        tool = self._tools.get(tool_name)
        if tool is None:
            return ToolOutcome(
                ok=False,
                tool_name=tool_name,
                error_type="validation_error",
                error_message=f"未注册的工具: {tool_name}",
                repair_hint=f"请从可用工具中选择: {', '.join(self.tool_names)}",
                duration_ms=_elapsed_ms(),
            )

        # 1) 熔断检查
        if not self.breakers.allow(context.run_id, tool_name):
            return ToolOutcome(
                ok=False,
                tool_name=tool_name,
                error_type="circuit_open",
                error_message=f"工具 {tool_name} 已触发熔断，暂时不可用",
                repair_hint=fallback_hint(tool_name),
                duration_ms=_elapsed_ms(),
            )

        # 2) Pydantic 参数校验（失败不抛 500，结构化回传模型自修正）
        try:
            parsed = tool.input_model.model_validate(arguments)
        except ValidationError as exc:
            outcome = ToolOutcome(
                ok=False,
                tool_name=tool_name,
                error_type="validation_error",
                error_message=_format_validation_error(exc),
                repair_hint=_build_repair_hint(exc, tool.input_model),
                duration_ms=_elapsed_ms(),
            )
            return self._finalize_failure(outcome, tool_name, context)

        # 3) 人工审批（高风险工具 / 导出策略 / 敏感字段全量明细提取）
        metadata = tool.metadata()
        decision = evaluate_hitl_risk(tool_name, metadata, arguments)
        if tool.requires_hitl and not decision.required:
            decision.required = True
            decision.reason = f"工具 {tool_name} 需要人工审批后执行"
            decision.risk_level = "high"
        if decision.required:
            hitl_timeout = float(context.settings.hitl_timeout_sec)
            result = await self._hitl().request_approval(
                context.run_id,
                tool_name,
                arguments,
                decision.reason,
                timeout_sec=hitl_timeout,
                emit=emit,
                risk_level=decision.risk_level,
            )
            if not result.approved:
                return ToolOutcome(
                    ok=False,
                    tool_name=tool_name,
                    evidence_id=None,
                    data={"approval_id": result.approval_id, "status": result.status},
                    error_type="hitl_rejected",
                    error_message=result.reason or "人工审批未通过",
                    repair_hint=(
                        "该高风险操作未获人工批准或已超时，请勿重复尝试该操作；"
                        "请改用只读统计/聚合方式安全地回答用户。"
                    ),
                    duration_ms=_elapsed_ms(),
                )

        # 4) 卸载执行 + 指数退避重试
        effective_timeout = (
            float(timeout_sec)
            if timeout_sec is not None
            else min(float(tool.timeout_sec), float(context.settings.tool_timeout_sec))
        )
        loop = asyncio.get_running_loop()

        async def _attempt() -> ToolOutcome:
            try:
                if tool.is_blocking:
                    func = partial(tool.run, parsed, context)
                    raw = await asyncio.wait_for(
                        loop.run_in_executor(self._executor, func), timeout=effective_timeout
                    )
                else:
                    raw = await asyncio.wait_for(
                        tool.arun(parsed, context), timeout=effective_timeout
                    )
            except asyncio.TimeoutError:
                return ToolOutcome(
                    ok=False,
                    tool_name=tool_name,
                    error_type="timeout",
                    error_message=f"工具 {tool_name} 执行超时（>{effective_timeout:.1f}s）",
                    repair_hint="请缩小查询/计算范围（如减少扫描行数、简化统计代码）后重试，或改用更轻量的工具。",
                )
            except GuardrailError as exc:
                return ToolOutcome(
                    ok=False,
                    tool_name=tool_name,
                    error_type=exc.error_type,  # type: ignore[arg-type]
                    error_message=exc.message,
                    repair_hint=exc.repair_hint,
                )
            except Exception as exc:  # noqa: BLE001
                return ToolOutcome(
                    ok=False,
                    tool_name=tool_name,
                    error_type="execution_error",
                    error_message=f"{type(exc).__name__}: {exc}",
                    repair_hint=f"{tool_name} 执行失败：请检查参数与输入数据后重试，或切换备用工具。",
                )
            if not isinstance(raw, ToolOutcome):
                raw = _coerce_outcome(raw, tool_name)
            return raw

        policy = self.retry_policy
        if max_attempts is not None:
            policy = RetryPolicy(
                max_attempts=max_attempts,
                base_delay=policy.base_delay,
                backoff_factor=policy.backoff_factor,
                max_delay=policy.max_delay,
            )

        outcome = await with_retry(
            _attempt,
            policy,
            should_retry=lambda o: (not o.ok) and retryable(o.error_type),
        )

        # 5) 统一补齐字段与熔断记账
        elapsed = _elapsed_ms()
        outcome.tool_name = tool_name
        outcome.duration_ms = elapsed
        if outcome.ok:
            if not outcome.evidence_id:
                outcome.evidence_id = f"ev_{uuid4().hex[:8]}"
            if not outcome.summary:
                outcome.summary = f"{tool_name} 执行成功"
            self.breakers.record_success(context.run_id, tool_name)
            return outcome

        # 失败：不保留半成品证据 ID
        outcome.evidence_id = None
        return self._finalize_failure(outcome, tool_name, context, started=started)

    def _finalize_failure(
        self,
        outcome: ToolOutcome,
        tool_name: str,
        context: ToolContext,
        *,
        started: float | None = None,
    ) -> ToolOutcome:
        if started is not None:
            outcome.duration_ms = int((time.perf_counter() - started) * 1000)
        # 仅瞬态执行失败（execution_error / timeout）计入连续失败熔断；
        # 参数校验错误、安全拦截、人工审批拒绝属于“确定性拒绝”，不计入熔断。
        opened = False
        if outcome.error_type in ("execution_error", "timeout"):
            opened = self.breakers.record_failure(context.run_id, tool_name)
        if opened:
            hint = fallback_hint(tool_name)
            outcome.repair_hint = f"{outcome.repair_hint} | {hint}" if outcome.repair_hint else hint
        elif tool_name == "sql_query" and outcome.error_type in ("execution_error", "timeout"):
            fallback = (
                "如 SQL 查询持续失败，可改用 pandas_stats 在受限沙箱中对数据集做统计计算。"
            )
            outcome.repair_hint = f"{outcome.repair_hint} | {fallback}" if outcome.repair_hint else fallback
        return outcome


# 进程级默认注册表：@tool_register 默认注册于此
default_registry: ToolRegistry = ToolRegistry()


def get_default_registry() -> ToolRegistry:
    return default_registry


def tool_register(
    *,
    name: str,
    description: str,
    when_to_use: str,
    when_not_to_use: str,
    risk_level: Literal["low", "medium", "high"] = "low",
    is_blocking: bool = True,
    timeout_sec: float = 15.0,
    version: str = "1.0.0",
    requires_hitl: bool = False,
    input_model: type[BaseModel] | None = None,
    registry: ToolRegistry | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """装饰器：将函数注册为可插拔工具。

    示例::

        @tool_register(
            name="my_tool",
            description="...",
            when_to_use="...",
            when_not_to_use="...",
            risk_level="low",
        )
        def my_tool(params: MyInput, ctx: ToolContext) -> ToolOutcome: ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        target = registry if registry is not None else default_registry
        tool = FunctionTool(
            func,
            name=name,
            description=description,
            when_to_use=when_to_use,
            when_not_to_use=when_not_to_use,
            risk_level=risk_level,
            is_blocking=is_blocking,
            timeout_sec=timeout_sec,
            version=version,
            requires_hitl=requires_hitl,
            input_model=input_model,
        )
        target.register(tool)
        setattr(func, "__tool_name__", name)
        setattr(func, "__tool__", tool)
        return func

    return decorator