"""Plan-and-Execute 执行器（planner.py）。

流程：
1. 规划：LLM 起草 PlanDraft -> 转为强契约 ExecutionPlan（plan_version=1），推送 plan_created；
2. 顺序执行每个 pending 步骤（步骤内最多 2 次决策：首次调用工具 -> 观测后总结或修正）；
3. 步骤失败（validation_error/execution_error/timeout）或证据不足（返回 0 行）时触发 Replan：
   调用 LLM 生成修订计划（plan_version+1，带 replan_reason），推送 plan_replanned 并执行新计划；
4. 被安全护栏拦截 / 人工审批拒绝 / 熔断（TERMINAL_BLOCK_TYPES）视为阻断性完成，不触发 Replan；
5. 最多 2 次 Replan，且总推理步数不超过 max_steps 预算。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.agent.prompts import build_plan_messages, build_replan_messages, build_react_messages
from app.schemas.agent import AgentDecision, ExecutionPlan, PlanDraft, PlanDraftStep, PlanStep

if TYPE_CHECKING:  # pragma: no cover
    from app.agent.context import RunContext
    from app.agent.engine import AgentEngine

TERMINAL_BLOCK_TYPES = {"security_blocked", "hitl_rejected", "circuit_open"}
MAX_REPLANS = 2


def _obs_insufficient(obs: dict | None) -> bool:
    """工具执行成功但返回 0 行（针对 sql_query / pandas_stats 的结构化结果表）。"""
    if not obs or not obs.get("ok"):
        return False
    data = obs.get("data") if isinstance(obs.get("data"), dict) else {}
    if obs.get("tool") in ("sql_query", "pandas_stats") and data.get("row_count") == 0:
        return True
    return False


class PlanAndExecuteExecutor:
    def __init__(self, engine: "AgentEngine") -> None:
        self.engine = engine

    # ------------------------------------------------------------------ 入口
    async def run(self, ctx: "RunContext") -> str:
        engine = self.engine
        # 规划本身消耗 1 个推理步
        ctx.working.increment_step()
        plan = await self._create_plan(ctx)
        ctx.working.set_plan(plan)
        plan_payload = plan.model_dump(mode="json")
        await engine.record_step(ctx, "plan", output=plan_payload, ok=True)
        await ctx.emit("plan_created", {"run_id": ctx.run_id, "plan": plan_payload})

        await self._execute_plan(ctx, plan)

        final_text = "\n".join(a.strip() for a in ctx.step_answers if a and a.strip())
        final_text = final_text[:1600]
        if not final_text:
            final_text = engine.fallback_final_text(ctx)
        return final_text

    # ------------------------------------------------------------------ 规划
    async def _create_plan(self, ctx: "RunContext") -> ExecutionPlan:
        engine = self.engine
        messages = build_plan_messages(
            query=ctx.user_query,
            dataset_summary=engine.dataset_summary(ctx),
            table_name=ctx.table_name,
            columns=ctx.columns,
            context_messages=ctx.context_messages,
            long_term_snippets=ctx.long_term_snippets,
            tools_text=engine.tools_text(ctx),
            max_steps=ctx.step_limit,
        )
        response = await engine.call_llm(ctx, messages=messages, task="plan", metadata=ctx.meta())
        try:
            draft = PlanDraft.model_validate_json(response.json_content())
        except Exception:  # noqa: BLE001 - LLM 输出异常时回退到确定性单步计划
            draft = engine.fallback_plan_draft(ctx)
        return self._to_plan(draft, objective_fallback=f"回答用户问题：{ctx.user_query}", version=1, replan_reason=None)

    @staticmethod
    def _to_plan(
        draft: PlanDraft,
        *,
        objective_fallback: str,
        version: int,
        replan_reason: str | None,
    ) -> ExecutionPlan:
        steps: list[PlanStep] = []
        for i, s in enumerate(draft.steps[:8], start=1):
            title = (s.title or f"步骤 {i}").strip()[:80]
            goal = (s.goal or title).strip()[:300]
            tool = (s.suggested_tool or None) if s.suggested_tool else None
            steps.append(PlanStep(step_id=i, title=title, goal=goal, suggested_tool=tool))
        if not steps:
            steps.append(
                PlanStep(
                    step_id=1,
                    title="直接给出分析结论",
                    goal="无需额外工具，直接回答用户问题",
                    suggested_tool=None,
                )
            )
        objective = (draft.objective or objective_fallback).strip()[:300]
        return ExecutionPlan(
            plan_version=version,
            objective=objective,
            steps=steps,
            replan_reason=replan_reason,
        )

    # ------------------------------------------------------------------ 执行
    async def _execute_plan(self, ctx: "RunContext", plan: ExecutionPlan) -> None:
        engine = self.engine
        while True:
            pending = [s for s in plan.steps if s.status == "pending"]
            if not pending:
                break
            if ctx.working.step_count >= ctx.step_limit:
                for s in pending:
                    s.status = "skipped"
                    s.result_summary = s.result_summary or "推理步数预算耗尽，未执行"
                break

            step = pending[0]
            step.status = "running"
            ok = await self._run_step(ctx, plan, step)
            if ok:
                step.status = "completed"
                continue

            step.status = "failed"
            for s in plan.steps:
                if s.status == "pending":
                    s.status = "skipped"
                    s.result_summary = s.result_summary or "因前序步骤失败触发 Replan 而跳过"

            if ctx.working.replan_count >= MAX_REPLANS or ctx.working.step_count >= ctx.step_limit:
                break

            new_plan = await self._replan(ctx, plan, step)
            ctx.working.set_plan(new_plan)
            plan = new_plan

    async def _run_step(
        self, ctx: "RunContext", plan: ExecutionPlan, step: PlanStep
    ) -> bool:
        """执行单个计划步骤；返回 True 表示完成（含阻断性完成），False 表示失败/证据不足。"""
        engine = self.engine
        obs_start = len(ctx.working.observations)
        tool_actions = 0

        for attempt in range(2):
            if ctx.working.step_count >= ctx.step_limit:
                step.result_summary = "推理步数预算耗尽，未能完成该步骤"
                return False
            ctx.working.increment_step()
            messages = build_react_messages(
                query=ctx.user_query,
                dataset_summary=engine.dataset_summary(ctx),
                table_name=ctx.table_name,
                columns=ctx.columns,
                context_messages=ctx.context_messages,
                long_term_snippets=ctx.long_term_snippets,
                previous_charts=ctx.previous_charts,
                history=ctx.working.observations,
                tools_text=engine.tools_text(ctx),
                step_count=ctx.working.step_count,
                max_steps=ctx.step_limit,
                plan_step=step.model_dump(mode="json"),
            )
            response = await engine.call_llm(
                ctx,
                messages=messages,
                task="react_decision",
                metadata=ctx.meta(
                    plan=plan.model_dump(mode="json"),
                    plan_step=step.model_dump(mode="json"),
                    plan_step_attempt=attempt,
                ),
            )
            try:
                decision = AgentDecision.model_validate_json(response.json_content())
            except Exception:  # noqa: BLE001
                decision = engine.fallback_decision(ctx)

            await engine.record_thought(ctx, decision, plan_step_id=step.step_id)

            if decision.action is None or decision.action in ("", "final_answer"):
                text = (decision.final_answer or "").strip()
                step_obs = ctx.working.observations[obs_start:]
                step_last = step_obs[-1] if step_obs else None
                if step_last is None:
                    # 无需工具的直答步骤
                    step.result_summary = (text or "直接给出结论")[:300]
                    if text:
                        ctx.step_answers.append(text)
                    return True
                if step_last.get("ok"):
                    if _obs_insufficient(step_last):
                        step.result_summary = "工具执行成功但返回 0 行结果，证据不足"
                        return False
                    step.result_summary = (text or step_last.get("summary") or "步骤执行成功")[:300]
                    if text:
                        ctx.step_answers.append(text)
                    return True
                if step_last.get("error_type") in TERMINAL_BLOCK_TYPES:
                    answer = text or engine.blocked_answer(step_last)
                    step.result_summary = answer[:300]
                    ctx.step_answers.append(answer)
                    return True
                step.result_summary = (
                    f"{step_last.get('error_type')}: {step_last.get('error_message') or '未知错误'}"
                )[:400]
                return False

            if decision.action not in ctx.registry:
                observation = {
                    "tool": decision.action,
                    "arguments": decision.action_input or {},
                    "ok": False,
                    "error_type": "validation_error",
                    "error_message": f"未注册的工具: {decision.action}",
                    "repair_hint": f"请从可用工具中选择: {', '.join(ctx.registry.tool_names)}",
                    "summary": "",
                    "evidence_id": None,
                    "data": None,
                    "plan_step_id": step.step_id,
                }
                ctx.working.add_tool_call(
                    decision.action,
                    decision.action_input or {},
                    ok=False,
                    summary="",
                    error_type="validation_error",
                )
                ctx.working.add_observation(observation)
                continue

            tool_actions += 1
            await engine.execute_tool(
                ctx,
                decision.action,
                decision.action_input or {},
                plan_step_id=step.step_id,
            )

        # 2 次决策均未产出最终回答：根据本步骤最后一次工具观测判定成功与否
        step_obs = ctx.working.observations[obs_start:]
        step_last = step_obs[-1] if step_obs else None
        if step_last is not None and step_last.get("ok"):
            if _obs_insufficient(step_last):
                step.result_summary = "工具执行成功但返回 0 行结果，证据不足"
                return False
            summary = str(step_last.get("summary") or "步骤执行成功")
            step.result_summary = summary[:300]
            answer = f"步骤「{step.title}」完成：{summary}"
            ctx.step_answers.append(answer[:500])
            return True
        if step_last is not None and step_last.get("error_type") in TERMINAL_BLOCK_TYPES:
            answer = engine.blocked_answer(step_last)
            step.result_summary = answer[:300]
            ctx.step_answers.append(answer)
            return True
        if step_last is None:
            step.result_summary = "该步骤未产生工具观测" if tool_actions == 0 else "该步骤未产生有效观测"
        else:
            step.result_summary = (
                f"{step_last.get('error_type')}: {step_last.get('error_message') or '未知错误'}"
            )[:400]
        return False

    # ------------------------------------------------------------------ Replan
    async def _replan(
        self, ctx: "RunContext", old_plan: ExecutionPlan, failed_step: PlanStep
    ) -> ExecutionPlan:
        engine = self.engine
        reason = failed_step.result_summary or "步骤执行失败或证据不足"
        ctx.working.increment_step()
        messages = build_replan_messages(
            query=ctx.user_query,
            previous_plan=old_plan.model_dump(mode="json"),
            replan_reason=reason,
            failed_step_title=failed_step.title,
            dataset_summary=engine.dataset_summary(ctx),
            table_name=ctx.table_name,
            columns=ctx.columns,
            history=ctx.working.observations,
            tools_text=engine.tools_text(ctx),
            max_steps=ctx.step_limit,
            steps_used=ctx.working.step_count,
        )
        response = await engine.call_llm(
            ctx,
            messages=messages,
            task="replan",
            metadata=ctx.meta(
                previous_plan=old_plan.model_dump(mode="json"),
                replan_reason=reason,
                failed_step_title=failed_step.title,
                failed_step_goal=failed_step.goal,
                failed_step_id=failed_step.step_id,
            ),
        )
        try:
            draft = PlanDraft.model_validate_json(response.json_content())
        except Exception:  # noqa: BLE001 - 回退到确定性的画像核查计划
            draft = PlanDraft(
                objective=f"步骤「{failed_step.title}」失败后调整计划",
                steps=[
                    PlanDraftStep(
                        title="改用数据画像核查问题",
                        goal="调用 csv_profiler 核查数据集字段与取值，定位前序步骤失败原因并给出说明",
                        suggested_tool="csv_profiler",
                    )
                ],
                replan_reason=reason[:200],
            )

        new_plan = self._to_plan(
            draft,
            objective_fallback=old_plan.objective,
            version=old_plan.plan_version + 1,
            replan_reason=(draft.replan_reason or reason)[:200],
        )
        ctx.working.replan_count += 1
        plan_payload = new_plan.model_dump(mode="json")
        await engine.record_step(
            ctx,
            "replan",
            tool_name=failed_step.suggested_tool,
            input={"failed_step": failed_step.model_dump(mode="json"), "replan_reason": reason},
            output=plan_payload,
            ok=True,
        )
        await ctx.emit(
            "plan_replanned",
            {
                "run_id": ctx.run_id,
                "plan": plan_payload,
                "previous_plan_version": old_plan.plan_version,
                "previous_plan": old_plan.model_dump(mode="json"),
                "reason": new_plan.replan_reason,
                "failed_step_title": failed_step.title,
            },
        )
        return new_plan