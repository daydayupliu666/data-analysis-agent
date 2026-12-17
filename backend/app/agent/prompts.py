"""Prompt 模板：供真实 LLM（LLM_MODE=openai）使用；Mock 模式走 metadata 确定性规则。

设计要点：
- 工具描述支持 full / basic 两种粒度（用于消融实验：when_to_use / when_not_to_use / risk_level / JSON Schema）；
- ReAct 决策要求模型仅输出 JSON（AgentDecision）；
- 规划器输出 PlanDraft JSON，Replan 输出修订后的 PlanDraft JSON；
- 报告撰写仅输出文字（ReportDraft），表格与图表证据由后端本地装配。
"""

from __future__ import annotations

import json
from typing import Any

from app.schemas.tool import ToolMetadata


def format_tools_for_prompt(metas: list[ToolMetadata], full_description: bool = True) -> str:
    """将工具元数据渲染为 Prompt 文本；basic 模式仅保留 name + 描述首句。"""
    blocks: list[str] = []
    for m in metas:
        if not full_description:
            first_sentence = (m.description or "").split("。")[0].strip()
            blocks.append(f"- {m.name}: {first_sentence}。")
            continue
        schema_text = json.dumps(m.json_schema, ensure_ascii=False)
        lines = [
            f"### {m.name} (v{m.version}, risk_level={m.risk_level})",
            f"- 描述: {m.description}",
            f"- When-to-use: {m.when_to_use}",
            f"- When-not-to-use: {m.when_not_to_use}",
            f"- 参数 JSON Schema: {schema_text}",
        ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _context_block(
    context_messages: list[dict[str, str]] | None,
    long_term_snippets: list[str] | None,
    previous_charts: list[dict[str, Any]] | None,
) -> str:
    parts: list[str] = []
    if long_term_snippets:
        parts.append("【长期记忆中的用户偏好】\n" + "\n".join(f"- {s}" for s in long_term_snippets[:5]))
    if context_messages:
        lines = [
            f"{'用户' if m.get('role') == 'user' else ('助手' if m.get('role') == 'assistant' else '系统')}: {str(m.get('content', ''))[:600]}"
            for m in context_messages[-12:]
        ]
        parts.append("【近期多轮对话上下文】\n" + "\n".join(lines))
    if previous_charts:
        chart = previous_charts[-1]
        parts.append(
            "【上一轮图表数据（可用于改图表类型）】\n"
            + json.dumps(
                {
                    "title": chart.get("title"),
                    "chart_type": chart.get("chart_type"),
                    "labels": chart.get("labels"),
                    "series": chart.get("series"),
                },
                ensure_ascii=False,
            )[:1200]
        )
    return "\n\n".join(parts)


def _dataset_block(
    dataset_summary: str,
    table_name: str | None,
    columns: list[dict[str, Any]] | None,
) -> str:
    col_names = [str(c.get("name")) for c in (columns or []) if isinstance(c, dict)]
    lines = [f"【当前数据集】{dataset_summary or '（未绑定数据集）'}"]
    if table_name:
        lines.append(f"SQLite 表名: {table_name}（SQL 中请使用该表名）")
    if col_names:
        lines.append("字段列表: " + ", ".join(col_names))
    return "\n".join(lines)


def _observations_block(history: list[dict[str, Any]] | None) -> str:
    if not history:
        return "【工具观测历史】尚无工具调用。"
    lines = ["【工具观测历史（按时间顺序）】"]
    for i, obs in enumerate(history, 1):
        status = "OK" if obs.get("ok") else f"FAILED({obs.get('error_type')})"
        lines.append(
            f"{i}. tool={obs.get('tool')} status={status} evidence_id={obs.get('evidence_id')} "
            f"summary={obs.get('summary')}"
        )
        if obs.get("error_message"):
            lines.append(f"   error={obs.get('error_message')} | repair_hint={obs.get('repair_hint')}")
        data = obs.get("data")
        if isinstance(data, dict):
            keep = {
                k: data.get(k)
                for k in ("columns", "rows", "row_count", "chart_type", "title", "image_url", "description")
                if k in data
            }
            if keep:
                txt = json.dumps(keep, ensure_ascii=False, default=str)
                lines.append("   data=" + (txt[:900] + "..." if len(txt) > 900 else txt))
    return "\n".join(lines)


def build_react_messages(
    *,
    query: str,
    dataset_summary: str = "",
    table_name: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    context_messages: list[dict[str, str]] | None = None,
    long_term_snippets: list[str] | None = None,
    previous_charts: list[dict[str, Any]] | None = None,
    history: list[dict[str, Any]] | None = None,
    tools_text: str = "",
    step_count: int = 1,
    max_steps: int = 4,
    plan_step: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    system = (
        "你是一个面向 CSV 数据集的智能数据分析助手（ReAct 执行器）。\n"
        "每轮只输出一个 JSON 对象（不要输出 JSON 之外的内容），格式：\n"
        '{"thought": "简短推理", "action": "工具名 或 null", "action_input": {参数}, "final_answer": "最终回答 或 null"}\n'
        "规则：\n"
        "1. 需要数据时调用工具；信息足够时 action=null 并给出 final_answer；\n"
        "2. 只能使用下列可用工具，参数必须符合其 JSON Schema；\n"
        "3. 工具失败时阅读 error_type / repair_hint 自行修正参数重试（validation_error），"
        "被 security_blocked / hitl_rejected / circuit_open 拦截时不要绕过，直接向用户说明；\n"
        "4. 结论必须基于工具返回的本地证据，不要编造数字；\n"
        "5. 图表工具优先使用 source_evidence_id + x_column + y_columns，从前序结果表直接取数；\n"
        "6. 用户要求记住的偏好会被系统自动抽取，无需调用工具。\n\n"
        f"【可用工具】\n{tools_text}"
    )
    user_parts = [_dataset_block(dataset_summary, table_name, columns)]
    ctx_text = _context_block(context_messages, long_term_snippets, previous_charts)
    if ctx_text:
        user_parts.append(ctx_text)
    user_parts.append(f"【当前用户问题】{query}")
    if plan_step:
        user_parts.append(
            "【当前计划步骤】\n"
            + json.dumps(
                {
                    "step_id": plan_step.get("step_id"),
                    "title": plan_step.get("title"),
                    "goal": plan_step.get("goal"),
                    "suggested_tool": plan_step.get("suggested_tool"),
                },
                ensure_ascii=False,
            )
            + "\n请只针对该步骤行动：调用合适工具，或给出该步骤的结论。"
        )
    user_parts.append(_observations_block(history))
    user_parts.append(f"【预算】已用推理步数 {step_count}/{max_steps}。请输出下一步 JSON 决策。")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def build_plan_messages(
    *,
    query: str,
    dataset_summary: str = "",
    table_name: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    context_messages: list[dict[str, str]] | None = None,
    long_term_snippets: list[str] | None = None,
    tools_text: str = "",
    max_steps: int = 8,
) -> list[dict[str, str]]:
    system = (
        "你是一个智能数据分析助手的规划器（Plan-and-Execute）。\n"
        "请把用户的分析任务拆解为 1~6 个有序子步骤，仅输出 JSON：\n"
        '{"objective": "任务目标", "steps": [{"title": "步骤标题", "goal": "该步骤要完成什么", "suggested_tool": "建议工具名或 null"}]}\n'
        "要求：每个步骤尽量对应一个明确的工具调用；先获取/汇总数据，再计算，最后绘图或给出结论；"
        "总步骤数与后续执行预算不超过 max_steps。\n\n"
        f"【可用工具】\n{tools_text}"
    )
    user_parts = [
        _dataset_block(dataset_summary, table_name, columns),
        f"【用户任务】{query}",
        f"【预算】执行阶段最多 {max_steps} 个推理步（含规划本身），请控制步骤数量。",
    ]
    ctx_text = _context_block(context_messages, long_term_snippets, None)
    if ctx_text:
        user_parts.insert(1, ctx_text)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def build_replan_messages(
    *,
    query: str,
    previous_plan: dict[str, Any],
    replan_reason: str,
    failed_step_title: str = "",
    dataset_summary: str = "",
    table_name: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    history: list[dict[str, Any]] | None = None,
    tools_text: str = "",
) -> list[dict[str, str]]:
    system = (
        "你是智能数据分析助手的规划器（Replan）。前序计划中的某一步失败了或证据不足，"
        "请根据失败原因调整剩余计划，仅输出 JSON：\n"
        '{"objective": "调整后的目标", "replan_reason": "为什么这样调整", "steps": [{"title": "步骤标题", "goal": "步骤目标", "suggested_tool": "建议工具名或 null"}]}\n'
        "要求：不要重复已失败的同一调用；如字段不存在或数据为空，可改用 csv_profiler 核查字段/画像后给出说明；"
        "如被安全护栏拦截，不要尝试绕过。\n\n"
        f"【可用工具】\n{tools_text}"
    )
    user_parts = [
        _dataset_block(dataset_summary, table_name, columns),
        f"【用户任务】{query}",
        f"【原计划】\n{json.dumps(previous_plan, ensure_ascii=False)}",
        f"【失败步骤】{failed_step_title}",
        f"【失败/证据不足原因】{replan_reason}",
        _observations_block(history),
        "请输出修订后的计划 JSON。",
    ]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def build_report_messages(
    *,
    query: str,
    final_text: str,
    evidence: list[dict[str, Any]],
    history: list[dict[str, Any]] | None = None,
    dataset_profile: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    evidence_brief: list[dict[str, Any]] = []
    for e in evidence:
        item = {k: v for k, v in e.items() if k not in ("rows",)}
        if e.get("type") == "table":
            item["rows_preview"] = (e.get("rows") or [])[:8]
        evidence_brief.append(item)
    system = (
        "你是智能数据分析助手的报告撰写器。表格与图表由系统从本地计算证据装配，"
        "你只负责撰写文字部分，必须输出 JSON：\n"
        '{"summary": "面向用户的结论摘要", "findings": [{"claim": "一条结论", "evidence_ids": ["引用的证据ID"]}], '
        '"limitations": ["局限性说明"]}\n'
        "硬性要求：\n"
        "1. findings 中的每一条都必须并只能引用下面证据列表里真实存在的 evidence_id；\n"
        "2. 数字必须与本地证据一致，不得编造；\n"
        "3. summary 简洁中文，<=400 字；limitations 说明缺失值、被拦截操作、未产生证据等边界；\n"
        "4. 若请求被安全护栏拦截或人工审批拒绝，明确说明未执行任何高危操作。"
    )
    user_parts = [
        f"【用户问题】{query}",
        f"【执行过程最终回答（供参考）】{final_text[:1500]}",
        "【本地证据列表】\n" + json.dumps(evidence_brief, ensure_ascii=False, default=str)[:6000],
    ]
    if dataset_profile:
        user_parts.append(
            "【数据集画像摘要】"
            + json.dumps(
                {
                    k: dataset_profile.get(k)
                    for k in ("row_count", "col_count", "missing_cells", "missing_ratio", "filename")
                    if k in dataset_profile
                },
                ensure_ascii=False,
            )
        )
    failed = [h for h in (history or []) if not h.get("ok")]
    if failed:
        user_parts.append(
            "【失败/被拦截的工具调用】"
            + json.dumps(
                [
                    {"tool": h.get("tool"), "error_type": h.get("error_type"), "error_message": h.get("error_message")}
                    for h in failed
                ],
                ensure_ascii=False,
            )[:1500]
        )
    user_parts.append("请输出 ReportDraft JSON。")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]