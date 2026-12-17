"""ReActExecutor：步数受限的 ReAct 执行循环（简单统计任务，默认 max_steps=4）。

循环：LLM 决策(thought/action) -> ToolRegistry 执行(action) -> 观测回填 -> 再决策 ...
直到 LLM 给出 final_answer（action=null）或步数预算耗尽。
所有 tool_call / tool_outcome / thought / token_usage 事件经 AgentEngine 统一推送。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.agent.prompts import build_react_messages
from app.schemas.agent import AgentDecision

if TYPE_CHECKING:  # pragma: no cover
    from app.agent.context import RunContext
    from app.agent.engine import AgentEngine


class ReActExecutor:
    def __init__(self, engine: "AgentEngine") -> None:
        self.engine = engine

    async def run(self, ctx: "RunContext") -> str:
        engine = self.engine
        final_text = ""

        while ctx.working.step_count < ctx.step_limit:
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
            )
            response = await engine.call_llm(
                ctx,
                messages=messages,
                task="react_decision",
                metadata=ctx.meta(),
            )
            try:
                decision = AgentDecision.model_validate_json(response.json_content())
            except Exception:  # noqa: BLE001 - LLM 输出非 JSON 时回退兜底
                decision = engine.fallback_decision(ctx)

            await engine.record_thought(ctx, decision, thought_only=True)

            if decision.action is None or decision.action in ("", "final_answer"):
                final_text = (decision.final_answer or "").strip()
                break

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
                    "plan_step_id": None,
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

            await engine.execute_tool(ctx, decision.action, decision.action_input or {})
        else:
            # 步数耗尽：基于已有本地证据给出确定性兜底结论
            final_text = ""

        if not final_text:
            final_text = engine.fallback_final_text(ctx)
        return final_text