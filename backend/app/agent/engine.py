"""AgentEngine：Agent 编排总引擎（统一管理 ReAct 与 Plan-and-Execute 执行循环）。

单次 run 的完整闭环：
run_started -> 会话/数据集准备 -> 长期记忆检索(Chroma + SQLite 降级) -> ComplexityRouter 路由(route_decision)
-> ReActExecutor 或 PlanAndExecuteExecutor（thought / tool_call / tool_outcome / hitl_* / plan_* 事件流）
-> 证据装配 + LLM 撰写 ReportDraft（结论与证据分离） -> AnalysisReport(report_final)
-> 短期记忆摘要压缩 -> 长期记忆偏好抽取 -> token_usage / done。

所有同步 IO（SQLite、ChromaDB、工具执行）均经 asyncio.to_thread / 线程池卸载，不阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator

from uuid import uuid4

from app.agent.context import RunContext
from app.agent.planner import PlanAndExecuteExecutor
from app.agent.prompts import build_report_messages, format_tools_for_prompt
from app.agent.react import ReActExecutor
from app.agent.router import ComplexityRouter, ForceMode
from app.config import Settings, get_settings
from app.guardrails.hitl import HitlManager, default_hitl_manager
from app.llm.base import BaseLLMClient
from app.llm.client import create_llm_client
from app.memory.long_term import LongTermMemory
from app.memory.short_term import ShortTermMemory
from app.memory.working import WorkingMemory
from app.schemas.agent import (
    AgentDecision,
    FindingDraft,
    PlanDraft,
    PlanDraftStep,
    ReportDraft,
)
from app.schemas.llm import LLMResponse
from app.schemas.report import AnalysisReport, ChartEvidence, FindingItem, TableEvidence
from app.schemas.tool import ToolOutcome
from app.storage.database import init_db
from app.storage.repository import Repository, estimate_cost_cny
from app.tools import CORE_TOOL_NAMES  # noqa: F401 - 导入即触发内置工具注册
from app.tools.registry import ToolContext, ToolRegistry, get_default_registry

TERMINAL_BLOCK_TYPES = {"security_blocked", "hitl_rejected", "circuit_open"}


class AgentEngine:
    """Agent 编排总引擎：ReAct / Plan-and-Execute 双模路由 + 证据可溯源报告。"""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm: BaseLLMClient | None = None,
        registry: ToolRegistry | None = None,
        repository: Repository | None = None,
        long_term: LongTermMemory | None = None,
        hitl_manager: HitlManager | None = None,
        router: ComplexityRouter | None = None,
        tool_desc_mode: str = "full",
        enable_compression: bool = True,
    ) -> None:
        self.settings = settings or get_settings()
        self.settings.ensure_directories()
        self.tool_desc_mode = tool_desc_mode if tool_desc_mode in ("full", "basic") else "full"
        self.enable_compression = bool(enable_compression)

        if repository is None:
            init_db(self.settings.sqlite_db_path)
            repository = Repository(self.settings.sqlite_db_path)
        self.repository = repository

        if long_term is None:
            long_term = LongTermMemory(
                repository,
                self.settings.chroma_persist_dir,
                chroma_enabled=self.settings.chroma_enabled,
            )
        self.long_term = long_term

        if llm is None:
            llm = create_llm_client(self.settings)
        self.llm = llm

        if registry is None:
            registry = get_default_registry()
        self.registry = registry
        # 统一 HITL 管理器：显式注入优先，否则使用注册表已有的或进程默认
        if hitl_manager is not None:
            self.registry.hitl_manager = hitl_manager
        elif self.registry.hitl_manager is None:
            self.registry.hitl_manager = default_hitl_manager

        if router is None:
            router = ComplexityRouter(
                react_max_steps=self.settings.react_max_steps,
                plan_max_steps=self.settings.plan_max_steps,
            )
        self.router = router

    async def aclose(self) -> None:
        try:
            await self.llm.aclose()
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== 主入口
    async def run(
        self,
        session_id: str | None,
        dataset_id: str | None,
        message: str,
        force_mode: ForceMode = "auto",
        emit: Any = None,
    ) -> AnalysisReport:
        """执行一次完整 run，返回强契约 AnalysisReport。"""
        message = (message or "").strip()
        if not message:
            raise ValueError("message 不能为空")
        session_id = session_id or f"sess_{uuid4().hex[:12]}"

        settings = self.settings
        repo = self.repository
        started = time.perf_counter()
        run_id = f"run_{uuid4().hex[:12]}"

        async def _emit(event_type: str, payload: dict[str, Any]) -> None:
            if emit is None:
                return
            try:
                await emit(event_type, payload)
            except Exception:  # noqa: BLE001 - 推送失败不影响主流程
                pass

        working = WorkingMemory(run_id=run_id, objective=message, dataset_id=dataset_id)
        chroma_degraded = False

        # ---- 1. 会话与数据集准备 ----
        await asyncio.to_thread(repo.ensure_session, session_id, dataset_id)
        if dataset_id is None:
            datasets = await asyncio.to_thread(repo.list_datasets)
            if datasets:
                dataset_id = datasets[0].get("dataset_id")
        info = None
        if dataset_id:
            info = await asyncio.to_thread(repo.get_dataset, dataset_id)
            if info is None:
                await _emit(
                    "error",
                    {
                        "run_id": run_id,
                        "error_type": "dataset_not_found",
                        "message": f"数据集不存在: {dataset_id}",
                    },
                )
                await _emit("done", {"run_id": run_id, "status": "failed"})
                raise ValueError(f"数据集不存在: {dataset_id}")

        await asyncio.to_thread(
            repo.create_run, run_id, session_id, dataset_id, message, status="running"
        )
        await _emit(
            "run_started",
            {
                "run_id": run_id,
                "session_id": session_id,
                "dataset_id": dataset_id,
                "query": message,
            },
        )

        try:
            table_name: str | None = None
            columns: list[dict[str, Any]] = []
            dataset_profile: dict[str, Any] = {}
            if info is not None:
                table_name = info.table_name
                prof = info.profile
                dataset_profile = {
                    "dataset_id": info.dataset_id,
                    "filename": info.filename,
                    "table_name": info.table_name,
                    "row_count": info.row_count,
                    "col_count": info.col_count,
                    "missing_cells": prof.missing_cells,
                    "missing_ratio": prof.missing_ratio,
                }
                columns = [
                    {
                        "name": c.name,
                        "dtype": c.dtype,
                        "null_count": c.null_count,
                        "null_ratio": c.null_ratio,
                        "unique_count": c.unique_count,
                        "min": c.min,
                        "max": c.max,
                        "mean": c.mean,
                        "sample_values": list(c.sample_values or [])[:8],
                    }
                    for c in prof.columns
                ]
                working.table_name = table_name
                working.dataset_id = dataset_id

            # ---- 2. 记忆与上下文 ----
            short_term = ShortTermMemory(
                session_id,
                repo,
                self.llm,
                window_size=settings.short_term_window,
                token_threshold=settings.compression_token_threshold,
            )
            context_messages = await asyncio.to_thread(short_term.build_context_messages)
            long_term_snippets, chroma_degraded = await self._retrieve_long_term(message)
            previous_charts = await self._load_previous_charts(session_id, exclude_run_id=run_id)

            # ---- 3. 复杂度路由 ----
            decision = self.router.route(message, force_mode=force_mode)
            await asyncio.to_thread(
                repo.update_run, run_id, route_mode=decision.mode, route_reason=decision.reason
            )
            await _emit("route_decision", {"run_id": run_id, **decision.model_dump(mode="json")})
            await self._record_step_safe(
                repo, run_id, 1, "route_decision", output=decision.model_dump(mode="json")
            )

            await asyncio.to_thread(short_term.add_message, "user", message, run_id=run_id)

            ctx = RunContext(
                run_id=run_id,
                session_id=session_id,
                dataset_id=dataset_id,
                user_query=message,
                table_name=table_name,
                settings=settings,
                llm=self.llm,
                registry=self.registry,
                repository=repo,
                working=working,
                short_term=short_term,
                long_term=self.long_term,
                route=decision,
                emit=_emit,
                columns=columns,
                dataset_profile=dataset_profile,
                context_messages=context_messages,
                long_term_snippets=long_term_snippets,
                previous_charts=previous_charts,
                step_limit=decision.max_steps,
                tool_desc_mode=self.tool_desc_mode,
            )
            ctx._step_index = 1

            # ---- 4. 执行（ReAct / Plan-and-Execute）----
            if decision.mode == "plan_and_execute":
                final_text = await PlanAndExecuteExecutor(self).run(ctx)
            else:
                final_text = await ReActExecutor(self).run(ctx)
            final_text = (final_text or "").strip() or self.fallback_final_text(ctx)

            # ---- 5. 报告撰写（证据与结论分离）----
            report = await self._build_report(ctx, final_text)

            await asyncio.to_thread(
                short_term.add_message, "assistant", report.summary, run_id=run_id
            )

            # ---- 6. 记忆维护 ----
            if self.enable_compression:
                await self._maybe_compress(ctx, short_term)
            await self._extract_long_term_memory(ctx)

            # ---- 7. 收尾持久化与事件 ----
            total_cost = estimate_cost_cny(working.prompt_tokens, working.completion_tokens)
            duration_ms = int((time.perf_counter() - started) * 1000)
            await asyncio.to_thread(
                repo.update_run,
                run_id,
                status="completed",
                step_count=working.step_count,
                prompt_tokens=working.prompt_tokens,
                completion_tokens=working.completion_tokens,
                total_tokens=working.total_tokens,
                estimated_cost_cny=total_cost,
                duration_ms=duration_ms,
                chroma_degraded=chroma_degraded,
                report_json=report.model_dump_json(),
            )
            await _emit(
                "token_usage",
                {
                    "run_id": run_id,
                    "prompt_tokens": working.prompt_tokens,
                    "completion_tokens": working.completion_tokens,
                    "total_tokens": working.total_tokens,
                    "estimated_cost_cny": total_cost,
                    "final": True,
                },
            )
            await _emit("report_final", report.model_dump(mode="json"))
            await _emit(
                "done",
                {
                    "run_id": run_id,
                    "status": "completed",
                    "step_count": working.step_count,
                    "duration_ms": duration_ms,
                },
            )
            return report
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            try:
                await asyncio.to_thread(
                    repo.update_run,
                    run_id,
                    status="failed",
                    step_count=working.step_count,
                    prompt_tokens=working.prompt_tokens,
                    completion_tokens=working.completion_tokens,
                    total_tokens=working.total_tokens,
                    duration_ms=duration_ms,
                    chroma_degraded=chroma_degraded,
                )
            except Exception:  # noqa: BLE001
                pass
            await _emit(
                "error",
                {"run_id": run_id, "error_type": type(exc).__name__, "message": str(exc)},
            )
            await _emit("done", {"run_id": run_id, "status": "failed", "duration_ms": duration_ms})
            raise

    async def stream(
        self,
        session_id: str | None,
        dataset_id: str | None,
        message: str,
        force_mode: ForceMode = "auto",
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """以异步生成器形式产出 (event_type, payload)，供 SSE 接口逐条推送。"""
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def emit(event_type: str, payload: dict[str, Any]) -> None:
            await queue.put((event_type, payload))

        async def runner() -> None:
            try:
                await self.run(session_id, dataset_id, message, force_mode=force_mode, emit=emit)
            except Exception:  # noqa: BLE001 - run() 已推送 error/done 事件
                pass
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    # ================================================================== LLM 调用
    async def call_llm(
        self,
        ctx: RunContext,
        *,
        messages: list[dict[str, str]],
        task: str,
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        response = await ctx.llm.complete(
            messages, task=task, metadata=metadata, temperature=temperature
        )
        usage = response.usage
        ctx.working.record_usage(usage.prompt_tokens, usage.completion_tokens)
        await ctx.emit(
            "token_usage",
            {
                "run_id": ctx.run_id,
                "task": task,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "cumulative_prompt_tokens": ctx.working.prompt_tokens,
                "cumulative_completion_tokens": ctx.working.completion_tokens,
                "cumulative_total_tokens": ctx.working.total_tokens,
                "estimated_cost_cny": estimate_cost_cny(
                    ctx.working.prompt_tokens, ctx.working.completion_tokens
                ),
                "model": usage.model,
            },
        )
        return response

    # ================================================================== 步骤记录
    async def _record_step_safe(
        self,
        repo: Repository,
        run_id: str,
        step_index: int,
        step_type: str,
        *,
        tool_name: str | None = None,
        input: Any = None,
        output: Any = None,
        ok: bool = True,
        duration_ms: int = 0,
    ) -> None:
        try:
            await asyncio.to_thread(
                repo.add_step,
                run_id,
                step_index,
                step_type,
                tool_name=tool_name,
                input=input,
                output=output,
                ok=ok,
                duration_ms=duration_ms,
            )
        except Exception:  # noqa: BLE001 - 步骤日志失败不影响主流程
            pass

    async def record_step(
        self,
        ctx: RunContext,
        step_type: str,
        *,
        tool_name: str | None = None,
        input: Any = None,
        output: Any = None,
        ok: bool = True,
        duration_ms: int = 0,
    ) -> None:
        await self._record_step_safe(
            ctx.repository,
            ctx.run_id,
            ctx.next_step_index(),
            step_type,
            tool_name=tool_name,
            input=input,
            output=output,
            ok=ok,
            duration_ms=duration_ms,
        )

    async def record_thought(
        self,
        ctx: RunContext,
        decision: AgentDecision,
        *,
        thought_only: bool = True,
        plan_step_id: int | None = None,
    ) -> None:
        final_answer = (decision.final_answer or "")[:1200] if decision.final_answer else None
        payload: dict[str, Any] = {
            "run_id": ctx.run_id,
            "step": ctx.working.step_count,
            "thought": decision.thought,
            "action": decision.action,
            "action_input": decision.action_input or {},
            "final_answer": final_answer,
        }
        if plan_step_id is not None:
            payload["plan_step_id"] = plan_step_id
        await self.record_step(
            ctx,
            "thought",
            tool_name=decision.action,
            input=decision.action_input if decision.action else None,
            output={"thought": decision.thought, "final_answer": final_answer},
            ok=True,
        )
        await ctx.emit("thought", payload)

    # ================================================================== 工具执行
    async def execute_tool(
        self,
        ctx: RunContext,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        plan_step_id: int | None = None,
    ) -> dict[str, Any]:
        arguments = dict(arguments or {})
        await ctx.emit(
            "tool_call",
            {
                "run_id": ctx.run_id,
                "tool": tool_name,
                "arguments": arguments,
                "plan_step_id": plan_step_id,
                "step": ctx.working.step_count,
            },
        )

        tool_context = ToolContext(
            run_id=ctx.run_id,
            settings=ctx.settings,
            dataset_id=ctx.dataset_id,
            table_name=ctx.table_name,
            emit=ctx.emit,
            # 图表工具通过 evidence_map 以 source_evidence_id 模式从证据表直接取数
            extra={"evidence_map": ctx.working.evidence_map},
        )
        try:
            outcome = await ctx.registry.execute(tool_name, arguments, tool_context, emit=ctx.emit)
        except Exception as exc:  # noqa: BLE001 - 防御性兜底：注册表内部已尽量结构化返回
            outcome = ToolOutcome(
                ok=False,
                tool_name=tool_name,
                error_type="execution_error",
                error_message=f"{type(exc).__name__}: {exc}",
                repair_hint="工具执行异常，请检查参数后重试，或改用其他工具。",
            )

        await ctx.emit(
            "tool_outcome",
            {
                "run_id": ctx.run_id,
                "tool": tool_name,
                "ok": outcome.ok,
                "error_type": outcome.error_type,
                "error_message": outcome.error_message,
                "repair_hint": outcome.repair_hint,
                "summary": outcome.summary,
                "evidence_id": outcome.evidence_id,
                "duration_ms": outcome.duration_ms,
                "plan_step_id": plan_step_id,
            },
        )
        await self.record_step(
            ctx,
            "tool_outcome",
            tool_name=tool_name,
            input=arguments,
            output=outcome.model_dump(mode="json"),
            ok=outcome.ok,
            duration_ms=outcome.duration_ms,
        )

        evidence_id = outcome.evidence_id if outcome.ok else None
        if outcome.ok and evidence_id:
            self._register_evidence(ctx, tool_name, arguments, outcome, evidence_id)

        ctx.working.add_tool_call(
            tool_name,
            arguments,
            ok=outcome.ok,
            evidence_id=evidence_id,
            summary=outcome.summary,
            error_type=outcome.error_type,
        )
        observation: dict[str, Any] = {
            "tool": tool_name,
            "arguments": arguments,
            "ok": outcome.ok,
            "error_type": outcome.error_type,
            "error_message": outcome.error_message,
            "repair_hint": outcome.repair_hint,
            "summary": outcome.summary,
            "evidence_id": evidence_id,
            "data": self._compact_data(tool_name, outcome.data),
            "plan_step_id": plan_step_id,
        }
        ctx.working.add_observation(observation)
        return observation

    def _register_evidence(
        self,
        ctx: RunContext,
        tool_name: str,
        arguments: dict[str, Any],
        outcome: ToolOutcome,
        evidence_id: str,
    ) -> None:
        data = outcome.data
        if not isinstance(data, dict):
            return
        # 图表证据
        if data.get("image_url"):
            ctx.working.add_evidence(
                evidence_id,
                {
                    "type": "chart",
                    "title": str(data.get("title") or "图表"),
                    "chart_type": str(data.get("chart_type") or "bar"),
                    "image_url": str(data.get("image_url")),
                    "description": str(data.get("description") or outcome.summary or ""),
                    "source_tool": tool_name,
                    "summary": outcome.summary,
                },
            )
            return
        # 结构化结果表证据（sql_query / pandas_stats）
        if (
            tool_name in ("sql_query", "pandas_stats")
            and isinstance(data.get("columns"), list)
            and isinstance(data.get("rows"), list)
            and all(isinstance(c, str) for c in data["columns"])
        ):
            columns = [str(c) for c in data["columns"]]
            all_rows = data["rows"]
            ctx.working.add_evidence(
                evidence_id,
                {
                    "type": "table",
                    "title": self._table_title(tool_name, arguments, columns),
                    "columns": columns,
                    "rows": all_rows[:200],
                    "row_count": int(data.get("row_count", len(all_rows))),
                    "source_tool": tool_name,
                    "summary": outcome.summary,
                },
            )
            return
        # 精确计算结果证据
        if tool_name == "decimal_calculator" and ("result" in data or "expression" in data):
            ctx.working.add_evidence(
                evidence_id,
                {
                    "type": "table",
                    "title": "精确计算结果",
                    "columns": ["expression", "result"],
                    "rows": [[str(data.get("expression") or ""), str(data.get("result") or "")]],
                    "row_count": 1,
                    "source_tool": tool_name,
                    "summary": outcome.summary,
                },
            )

    @staticmethod
    def _table_title(tool_name: str, arguments: dict[str, Any], columns: list[str]) -> str:
        if tool_name == "pandas_stats":
            desc = str(arguments.get("description") or "").strip()
            return (desc or "Pandas 统计分析结果")[:80]
        if tool_name == "sql_query":
            return "SQL 查询结果"
        return "查询结果"

    @staticmethod
    def _compact_data(tool_name: str, data: Any) -> Any:
        """压缩工具返回数据用于 LLM 观测（保留判定所需字段，避免 prompt 过长）。"""
        if isinstance(data, dict):
            if tool_name == "csv_profiler":
                columns = []
                for c in data.get("columns") or []:
                    if isinstance(c, dict):
                        columns.append(
                            {
                                "name": c.get("name"),
                                "dtype": c.get("dtype"),
                                "null_count": c.get("null_count"),
                                "null_ratio": c.get("null_ratio"),
                                "unique_count": c.get("unique_count"),
                                "sample_values": c.get("sample_values") or [],
                            }
                        )
                return {
                    "dataset_id": data.get("dataset_id"),
                    "filename": data.get("filename"),
                    "table_name": data.get("table_name"),
                    "row_count": data.get("row_count"),
                    "col_count": data.get("col_count"),
                    "encoding": data.get("encoding"),
                    "missing_cells": data.get("missing_cells"),
                    "missing_ratio": data.get("missing_ratio"),
                    "columns": columns,
                }
            out = dict(data)
            rows = out.get("rows")
            cols = out.get("columns")
            if (
                isinstance(rows, list)
                and isinstance(cols, list)
                and all(isinstance(c, str) for c in cols)
            ):
                out["row_count"] = out.get("row_count", len(rows))
                out["rows"] = rows[:40]
                out["rows_truncated"] = len(rows) > 40
            return out
        if isinstance(data, (list, str, int, float, bool, type(None))):
            return data
        return str(data)

    # ================================================================== 报告装配
    async def _build_report(self, ctx: RunContext, final_text: str) -> AnalysisReport:
        evidence_for_llm: list[dict[str, Any]] = []
        for eid, ev in ctx.working.evidence_map.items():
            if ev.get("type") == "table":
                evidence_for_llm.append(
                    {
                        "evidence_id": eid,
                        "type": "table",
                        "title": ev.get("title"),
                        "columns": ev.get("columns"),
                        "rows": (ev.get("rows") or [])[:30],
                        "row_count": ev.get("row_count"),
                        "source_tool": ev.get("source_tool"),
                        "summary": ev.get("summary"),
                    }
                )
            elif ev.get("type") == "chart":
                evidence_for_llm.append(
                    {
                        "evidence_id": eid,
                        "type": "chart",
                        "title": ev.get("title"),
                        "chart_type": ev.get("chart_type"),
                        "image_url": ev.get("image_url"),
                        "description": ev.get("description"),
                        "source_tool": ev.get("source_tool"),
                        "summary": ev.get("summary"),
                    }
                )

        draft: ReportDraft | None = None
        messages = build_report_messages(
            query=ctx.user_query,
            final_text=final_text,
            evidence=evidence_for_llm,
            history=ctx.working.observations,
            dataset_profile=ctx.dataset_profile,
        )
        try:
            response = await self.call_llm(
                ctx,
                messages=messages,
                task="report",
                metadata=ctx.meta(evidence=evidence_for_llm, final_text=final_text),
            )
            draft = ReportDraft.model_validate_json(response.json_content())
        except Exception:  # noqa: BLE001 - LLM 输出异常时使用确定性兜底报告
            draft = None
        if draft is None:
            draft = self._fallback_report_draft(ctx, final_text)

        valid_ids = set(ctx.working.evidence_map.keys())
        findings: list[FindingItem] = []
        for f in draft.findings:
            claim = (f.claim or "").strip()
            if not claim:
                continue
            ids = [i for i in f.evidence_ids if i in valid_ids]
            if f.evidence_ids and not ids:
                # 引用了不存在的 evidence_id：视为幻觉结论，直接丢弃
                continue
            findings.append(FindingItem(claim=claim[:400], evidence_ids=ids))

        tables = [
            TableEvidence(
                evidence_id=str(e["evidence_id"]),
                title=str(e.get("title") or "查询结果"),
                columns=[str(c) for c in (e.get("columns") or [])],
                rows=list(e.get("rows") or []),
                row_count=int(e.get("row_count", len(e.get("rows") or []))),
                source_tool=str(e.get("source_tool") or "sql_query"),
            )
            for e in ctx.working.table_evidences()
        ]
        charts = [
            ChartEvidence(
                evidence_id=str(e["evidence_id"]),
                title=str(e.get("title") or "图表"),
                chart_type=str(e.get("chart_type") or "bar"),
                image_url=str(e.get("image_url") or ""),
                description=str(e.get("description") or ""),
            )
            for e in ctx.working.chart_evidences()
        ]

        summary = (draft.summary or "").strip() or final_text.strip() or "已完成分析。"
        limitations = [str(x).strip() for x in draft.limitations if str(x).strip()][:4]
        if not limitations:
            limitations = ["结论基于当前已上传数据集的本地计算结果，未引入外部数据源。"]
        return AnalysisReport(
            run_id=ctx.run_id,
            summary=summary[:1600],
            findings=findings[:8],
            tables=tables,
            charts=charts,
            limitations=limitations,
        )

    def _fallback_report_draft(self, ctx: RunContext, final_text: str) -> ReportDraft:
        findings: list[FindingDraft] = []
        for eid, ev in ctx.working.evidence_map.items():
            if ev.get("type") == "table":
                cols = ev.get("columns") or []
                rows = ev.get("rows") or []
                if rows:
                    preview = "，".join(
                        f"{c}={v}" for c, v in zip(cols[:4], list(rows[0])[:4])
                    )
                    findings.append(
                        FindingDraft(
                            claim=f"依据{ev.get('title')}（共 {ev.get('row_count', len(rows))} 行），首行结果：{preview}。"[:240],
                            evidence_ids=[eid],
                        )
                    )
            elif ev.get("type") == "chart":
                findings.append(
                    FindingDraft(
                        claim=f"图表《{ev.get('title')}》已基于本地计算数据生成。",
                        evidence_ids=[eid],
                    )
                )
        limitations: list[str] = []
        err_types = {o.get("error_type") for o in ctx.working.observations if o.get("error_type")}
        if err_types & {"security_blocked", "hitl_rejected"}:
            limitations.append("请求包含被安全护栏拦截或被人工审批拒绝的高危操作，系统未执行该操作。")
        limitations.append("结论基于当前已上传数据集的本地计算结果，未引入外部数据源。")
        return ReportDraft(
            summary=(final_text or "已完成分析。")[:1400],
            findings=findings[:6],
            limitations=limitations[:4],
        )

    # ================================================================== 兜底决策
    @staticmethod
    def blocked_answer(obs: dict[str, Any]) -> str:
        et = obs.get("error_type")
        err = obs.get("error_message") or ""
        hint = obs.get("repair_hint") or ""
        tool = obs.get("tool") or "工具"
        if et == "security_blocked":
            return (
                f"该操作已被安全护栏拦截，未执行任何修改。原因：{err}。"
                + (f"修复建议：{hint}" if hint else "")
                + " 如需分析数据，我可以使用只读 SQL 或安全统计工具继续为您服务。"
            )
        if et == "hitl_rejected":
            return f"该高风险操作需要人工审批，但审批未通过（{err}），已安全中止，未产生任何副作用。"
        if et == "circuit_open":
            return f"工具 {tool} 因连续失败已触发熔断，暂时无法调用。{hint}"
        if et == "timeout":
            return f"工具 {tool} 执行超时：{err}。{hint}"
        if et == "validation_error":
            return f"工具参数校验未通过：{err}。{hint}"
        return f"工具 {tool} 执行失败：{err}。{hint}"

    def fallback_final_text(self, ctx: RunContext) -> str:
        observations = ctx.working.observations
        last = observations[-1] if observations else None
        if last is not None and not last.get("ok") and last.get("error_type") in TERMINAL_BLOCK_TYPES:
            return self.blocked_answer(last)

        parts: list[str] = []
        for t in ctx.working.table_evidences()[-2:]:
            cols = [str(c) for c in (t.get("columns") or [])]
            rows = t.get("rows") or []
            previews = [
                "，".join(f"{c}={v}" for c, v in zip(cols, list(r)[: len(cols)]))
                for r in rows[:3]
            ]
            parts.append(
                f"证据 {t.get('evidence_id')}（{t.get('title')}，共 {t.get('row_count')} 行）："
                + "；".join(previews)
            )
        for c in ctx.working.chart_evidences()[-1:]:
            parts.append(
                f"图表《{c.get('title')}》已生成：{c.get('image_url')}（证据 {c.get('evidence_id')}）"
            )
        # 成功执行但未产生表格/图表证据的工具（如已获批的 data_export、decimal_calculator、csv_profiler）
        seen_summaries: set[str] = set()
        for o in observations:
            if not o.get("ok") or o.get("evidence_id"):
                continue
            summary = str(o.get("summary") or "").strip()
            if not summary or summary in seen_summaries:
                continue
            seen_summaries.add(summary)
            parts.append(f"{o.get('tool')}：{summary}")
            if len(seen_summaries) >= 3:
                break
        if parts:
            return ("基于本地计算证据的分析结果：\n" + "\n".join(parts))[:1400]

        failed = [o for o in observations if not o.get("ok")]
        if failed:
            if last is not None and not last.get("ok"):
                return self.blocked_answer(last)
            return (
                "未能完成请求："
                + "；".join(
                    f"{o.get('tool')} 失败（{o.get('error_type')}）：{o.get('error_message')}"
                    for o in failed[:3]
                )
            )[:800]
        return "已完成处理，但本次请求未产生可引用的本地计算证据。"

    def fallback_decision(self, ctx: RunContext) -> AgentDecision:
        return AgentDecision(
            thought="LLM 输出无法解析为结构化决策，基于已有本地证据兜底回答。",
            action=None,
            final_answer=self.fallback_final_text(ctx),
        )

    def fallback_plan_draft(self, ctx: RunContext) -> PlanDraft:
        return PlanDraft(
            objective=f"回答用户问题：{ctx.user_query}"[:200],
            steps=[
                PlanDraftStep(
                    title="查询数据集总体概览",
                    goal="调用 sql_query 获取数据集总体概览",
                    suggested_tool="sql_query",
                )
            ],
            replan_reason=None,
        )

    # ================================================================== Prompt 辅助
    def dataset_summary(self, ctx: RunContext) -> str:
        p = ctx.dataset_profile or {}
        if not p:
            return "（未绑定数据集）"
        try:
            ratio_pct = float(p.get("missing_ratio") or 0.0) * 100
        except (TypeError, ValueError):
            ratio_pct = 0.0
        return (
            f"文件 {p.get('filename')}，{p.get('row_count')} 行 × {p.get('col_count')} 列，"
            f"缺失单元格 {p.get('missing_cells')} 个（{ratio_pct:.2f}%）"
        )

    def tools_text(self, ctx: RunContext) -> str:
        return format_tools_for_prompt(
            ctx.registry.list_metadata(), full_description=(ctx.tool_desc_mode == "full")
        )

    # ================================================================== 记忆维护
    async def _retrieve_long_term(self, query: str) -> tuple[list[str], bool]:
        if self.long_term is None:
            return [], False
        degraded = bool(self.long_term.chroma_degraded)
        try:
            memories = await asyncio.to_thread(self.long_term.retrieve_memories, query, 3)
        except Exception:  # noqa: BLE001 - 长期记忆失败不影响主流程
            memories = []
        if self.long_term.chroma_degraded:
            degraded = True
        snippets: list[str] = []
        for m in memories or []:
            content = str(m.get("content") or "").strip()
            if content and content not in snippets:
                snippets.append(content)
        return snippets[:3], degraded

    async def _load_previous_charts(
        self, session_id: str, *, exclude_run_id: str
    ) -> list[dict[str, Any]]:
        """从本会话最近一次包含图表的 run 中恢复图表数据（供“换成折线图”等多轮追问使用）。"""
        try:
            runs = await asyncio.to_thread(self.repository.list_runs, session_id)
        except Exception:  # noqa: BLE001
            return []
        for run in runs or []:
            rid = getattr(run, "run_id", None)
            if not rid or rid == exclude_run_id:
                continue
            try:
                steps = await asyncio.to_thread(self.repository.get_steps, rid)
            except Exception:  # noqa: BLE001
                steps = []
            for st in reversed(steps or []):
                if st.tool_name != "chart_generator" or not st.ok:
                    continue
                output = st.output if isinstance(st.output, dict) else {}
                data = output.get("data") if isinstance(output.get("data"), dict) else output
                if isinstance(data, dict) and data.get("labels") and data.get("series"):
                    return [
                        {
                            "title": data.get("title") or "图表",
                            "chart_type": data.get("chart_type") or "bar",
                            "labels": data.get("labels"),
                            "series": data.get("series"),
                        }
                    ]
        return []

    async def _maybe_compress(self, ctx: RunContext, short_term: ShortTermMemory) -> None:
        try:
            comp = await short_term.maybe_compress()
        except Exception:  # noqa: BLE001 - 压缩失败不影响主流程
            return
        if comp is None:
            return
        usage = comp.usage
        if usage.prompt_tokens or usage.completion_tokens:
            ctx.working.record_usage(usage.prompt_tokens, usage.completion_tokens)
            await ctx.emit(
                "token_usage",
                {
                    "run_id": ctx.run_id,
                    "task": "summarize",
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "total_tokens": usage.total_tokens,
                    "cumulative_total_tokens": ctx.working.total_tokens,
                    "estimated_cost_cny": estimate_cost_cny(
                        ctx.working.prompt_tokens, ctx.working.completion_tokens
                    ),
                    "model": usage.model,
                },
            )
        payload = {
            "run_id": ctx.run_id,
            "summary": comp.summary_text,
            "compressed_message_ids": comp.compressed_message_ids,
            "tokens_before": comp.tokens_before,
            "tokens_after": comp.tokens_after,
            "tokens_saved": comp.tokens_saved,
        }
        await self.record_step(ctx, "context_compressed", output=payload, ok=True)
        await ctx.emit("context_compressed", payload)

    async def _extract_long_term_memory(self, ctx: RunContext) -> None:
        if self.long_term is None:
            return
        try:
            messages = [
                {
                    "role": "system",
                    "content": (
                        "从用户问题中抽取值得长期记住的用户偏好/习惯（如图表类型偏好、默认筛选区域）。"
                        '仅输出 JSON：{"memories":[{"content":"...","memory_type":"preference","keywords":["..."]}]}；'
                        '没有值得记住的内容则输出 {"memories":[]}。'
                    ),
                },
                {"role": "user", "content": ctx.user_query},
            ]
            response = await self.call_llm(
                ctx,
                messages=messages,
                task="memory_extract",
                metadata=ctx.meta(),
            )
            payload = json.loads(response.json_content() or "{}")
            memories = payload.get("memories") if isinstance(payload, dict) else []
            for item in (memories or [])[:3]:
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                await asyncio.to_thread(
                    self.long_term.save_memory,
                    ctx.session_id,
                    content,
                    str(item.get("memory_type") or "preference"),
                    item.get("keywords") or None,
                )
        except Exception:  # noqa: BLE001 - 长期记忆抽取失败不影响主流程
            pass