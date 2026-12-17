"""Prompt 模板：供真实 LLM（LLM_MODE=openai）使用；Mock 模式走 metadata 确定性规则。

设计要点：
- 工具描述支持 full / basic 两种粒度（用于消融实验：when_to_use / when_not_to_use / risk_level / JSON Schema）；
- 数据集块包含每列的类型、缺失、样例值，避免模型对文本日期字段写出 `month = 10` 之类的错误条件；
- 工具观测历史以可读表格/画像形式渲染（不再按 900 字符盲截断），保证模型看到完整行与缺失列画像；
- ReAct 决策要求模型仅输出 JSON（AgentDecision），并在最后一步强制收敛输出 final_answer；
- 规划器限制为 1~3 个步骤（规划 1 步 + 每步约 2 步推理，总预算受 max_steps 约束）；
- 报告撰写仅输出文字（ReportDraft），表格与图表证据由后端本地装配，且显式提供“成功执行的非证据工具结果”
  （如已获批的 data_export），防止报告撰写器幻觉为“被安全护栏拦截”。
"""

from __future__ import annotations

import json
from typing import Any

from app.schemas.tool import ToolMetadata

# 观测/数据集中单张表格最多展示的行数（与 engine._compact_data 的截断上限保持一致）
_OBS_MAX_ROWS = 40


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


def _fmt_num(v: Any, digits: int = 4) -> str:
    try:
        return f"{float(v):.{digits}f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(v)


def _fmt_cell(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return str(v)


def _column_line(c: dict[str, Any]) -> str:
    """渲染单列画像（数据集块与 csv_profiler 观测共用）。"""
    name = c.get("name")
    dtype = c.get("dtype") or "?"
    null_count = c.get("null_count")
    null_ratio = c.get("null_ratio")
    try:
        ratio_txt = f"{float(null_ratio) * 100:.2f}%" if null_ratio is not None else "?"
    except (TypeError, ValueError):
        ratio_txt = "?"
    parts = [f"{name}[{dtype}] 缺失 {null_count}（{ratio_txt}）"]
    if c.get("unique_count") is not None:
        parts.append(f"唯一值 {c.get('unique_count')}")
    samples = c.get("sample_values") or []
    if samples:
        sample_txt = ", ".join(json.dumps(s, ensure_ascii=False, default=str) for s in samples[:4])
        parts.append(f"样例 [{sample_txt}]")
    stat_bits: list[str] = []
    for key, label in (("min", "min"), ("max", "max"), ("mean", "mean")):
        if c.get(key) is not None:
            stat_bits.append(f"{label}={_fmt_num(c.get(key))}")
    if stat_bits:
        parts.append(" ".join(stat_bits))
    return "  - " + "；".join(parts)


def _dataset_block(
    dataset_summary: str,
    table_name: str | None,
    columns: list[dict[str, Any]] | None,
) -> str:
    cols = [c for c in (columns or []) if isinstance(c, dict)]
    lines = [f"【当前数据集】{dataset_summary or '（未绑定数据集）'}"]
    if table_name:
        lines.append(f"SQLite 表名: {table_name}（SQL 中请使用该表名）")
    if cols:
        lines.append(
            "字段画像（dtype/缺失/样例值；SQL 中字符串与日期字段必须按样例格式加单引号，例如 "
            "month = '2026-10'、order_date BETWEEN '2026-09-01' AND '2026-09-30'，禁止写成 month = 10 这类数字比较）："
        )
        for c in cols[:40]:
            lines.append(_column_line(c))
        if len(cols) > 40:
            lines.append("  - ...（其余列省略）")
    return "\n".join(lines)


def _render_profiler_data(data: dict[str, Any]) -> str:
    lines: list[str] = []
    missing_cells = data.get("missing_cells")
    missing_ratio = data.get("missing_ratio")
    try:
        mr_txt = f"{float(missing_ratio) * 100:.2f}%" if missing_ratio is not None else "?"
    except (TypeError, ValueError):
        mr_txt = "?"
    lines.append(
        f"   总览: {data.get('row_count')} 行 × {data.get('col_count')} 列；"
        f"缺失单元格 {missing_cells}（{mr_txt}）；encoding={data.get('encoding')}"
    )
    cols = [c for c in (data.get("columns") or []) if isinstance(c, dict)]
    if cols:
        lines.append("   列画像:")
        for c in cols[:40]:
            lines.append("   " + _column_line(c))
        missing_cols = [c for c in cols if (c.get("null_count") or 0) > 0]
        if missing_cols:
            ranked = sorted(missing_cols, key=lambda c: -(c.get("null_count") or 0))
            lines.append(
                "   缺失列排序（缺失最多在前）: "
                + "，".join(
                    f"{c.get('name')}（{int(c.get('null_count') or 0)} 个，"
                    f"{float(c.get('null_ratio') or 0) * 100:.2f}%）"
                    for c in ranked
                )
            )
        else:
            lines.append("   缺失列排序: 无缺失列")
    return "\n".join(lines)


def _render_table_data(data: dict[str, Any]) -> str | None:
    cols = data.get("columns")
    rows = data.get("rows")
    if not (
        isinstance(cols, list)
        and isinstance(rows, list)
        and cols
        and all(isinstance(c, str) for c in cols)
    ):
        return None
    lines: list[str] = []
    if data.get("description"):
        lines.append(f"   description={str(data.get('description'))[:200]}")
    lines.append("   列: " + " | ".join(cols))
    shown = rows[:_OBS_MAX_ROWS]
    row_count = data.get("row_count", len(rows))
    truncated = bool(data.get("rows_truncated")) or (
        isinstance(row_count, (int, float)) and row_count > len(shown)
    )
    lines.append(
        f"   返回行数 row_count={row_count}；下方展示 {len(shown)} 行"
        + ("（其余行已截断，如需完整数据请用聚合/过滤减少行数）" if truncated else "")
    )
    if not rows:
        lines.append("   （0 行结果：结果为空。请检查过滤条件/字段取值格式，先查 DISTINCT 或 csv_profiler，不要原样重复同一调用）")
    for idx, r in enumerate(shown, 1):
        if isinstance(r, (list, tuple)):
            lines.append(f"   {idx}) " + " | ".join(_fmt_cell(v) for v in r))
        elif isinstance(r, dict):
            lines.append(f"   {idx}) " + " | ".join(f"{k}={_fmt_cell(r.get(k))}" for k in cols))
    return "\n".join(lines)


def _render_chart_data(data: dict[str, Any]) -> str:
    keep = {
        k: data.get(k)
        for k in ("chart_type", "title", "image_url", "description", "labels", "series")
        if k in data
    }
    txt = json.dumps(keep, ensure_ascii=False, default=str)
    return "   chart=" + (txt[:1800] + "..." if len(txt) > 1800 else txt)


def _render_generic_data(data: dict[str, Any]) -> str:
    keep = {
        k: v
        for k, v in data.items()
        if k not in ("code", "sql") and v is not None and v != "" and v != []
    }
    if not keep:
        return ""
    txt = json.dumps(keep, ensure_ascii=False, default=str)
    return "   data=" + (txt[:1200] + "..." if len(txt) > 1200 else txt)


def _observations_block(history: list[dict[str, Any]] | None, tool_name: str | None = None) -> str:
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
            rendered: str | None = None
            if obs.get("tool") == "csv_profiler" or ("dataset_id" in data and "missing_cells" in data):
                rendered = _render_profiler_data(data)
            elif "image_url" in data and "chart_type" in data:
                rendered = _render_chart_data(data)
            else:
                rendered = _render_table_data(data)
                if rendered is None:
                    rendered = _render_generic_data(data)
            if rendered:
                lines.append(rendered)
        elif data is not None and not isinstance(data, (dict, list)):
            lines.append(f"   data={str(data)[:400]}")
    return "\n".join(lines)


def _react_system_prompt(tools_text: str) -> str:
    return (
        "你是一个面向 CSV 数据集的智能数据分析助手（ReAct 执行器）。\n"
        "每轮只输出一个 JSON 对象（不要输出 JSON 之外的内容），格式：\n"
        '{"thought": "简短推理", "action": "工具名 或 null", "action_input": {参数}, "final_answer": "最终回答 或 null"}\n'
        "规则：\n"
        "1. 需要数据时调用工具；当观测中的信息已足够回答用户问题时，必须立即停止调用工具：action=null 并给出 final_answer。"
        "不要重复调用已成功的工具，也不要在已有足够证据后继续额外调用工具。\n"
        "2. 只能使用下列可用工具，参数必须符合其 JSON Schema；同一工具调用成功后不要原样重复。"
        "若观测显示返回行数被截断（row_count 大于展示行数），说明你只看到了部分行，应改用聚合/筛选得到完整汇总，不要只看前几行下结论。"
        "注意：pandas_stats 的预置变量 df 始终是原始数据集全量表（不是上一步 SQL 的聚合结果），列名以【字段画像】为准"
        "（month 等文本列的值是字符串，如 '2026-08'）；若要在聚合结果上二次计算，请在 pandas 代码里直接从 df 重新 groupby/pivot，"
        "不要引用上一步 SQL 的别名列（如 total_revenue）。"
        "pandas_stats 的 result 请直接赋值为单个 DataFrame（列名即结果表列名）；不要把多个 DataFrame 包在 dict 里返回"
        "（如 {'a': df1, 'b': df2}），否则会被折叠成 key/value 两列，后续图表无法按列名取数。\n"
        "3. 工具失败时阅读 error_type / repair_hint 自行修正参数重试（validation_error / execution_error）；"
        "被 security_blocked / hitl_rejected / circuit_open 拦截时不要绕过，直接向用户说明；同一错误不要原样重复超过一次。\n"
        "4. 结论必须基于工具返回的本地证据，不要编造数字；final_answer 要写出用户关心的所有关键数值（金额、占比、增长率、相关系数等）与对应实体名称（渠道/品类/会员等级/时间等）。\n"
        "5. 若工具返回 0 行结果或数值全为 NULL：通常是过滤条件的取值/格式与数据不一致。"
        "请先调用 csv_profiler 或 SELECT DISTINCT 列 查看真实取值，再按真实格式修改条件重试，不要原样重复同一条 SQL。\n"
        "6. 字段格式（重要）：SQL 中字符串与日期字段必须使用【字段画像】样例值中的格式并加单引号"
        "（例如 month 样例为 \"2026-10\"，条件写 WHERE month = '2026-10'；order_date 样例为 \"2026-09-15\"，"
        "范围写 BETWEEN '2026-09-01' AND '2026-09-30'）；不要对文本字段直接用数字比较；对未知取值先用 SELECT DISTINCT 确认。\n"
        "7. 排名/最高/对比/趋势类问题：SQL 或统计工具必须返回完整的分组明细表（包含所有分组行），"
        "不要在 SQL 中 LIMIT 1 只返回第一名；结论可直接依据明细表得出。\n"
        "8. 指标口径（必须遵守；若计划步骤文字中的公式与此不一致，以本口径为准）：\n"
        "   - 平均客单价 = 总销售额 ÷ 订单数 = SUM(revenue) / COUNT(DISTINCT order_id)（等价于 AVG(revenue)）；不是总销售额 ÷ 商品件数（SUM(quantity)）；"
        "问及总额/客单价/订单量时，结果表应同时给出 总销售额、订单数（订单量）、平均客单价 三列；\n"
        "   - 毛利率 = (销售额合计 − 成本合计) ÷ 销售额合计 × 100%（先按维度汇总后再算，不要对订单级毛利率取简单平均）；\n"
        "   - 增长率/环比 = (本期 − 上期) ÷ 上期 × 100%，需覆盖所有分组并输出每个分组的增长率；\n"
        "   - 相关性用 Pearson 相关系数：用 pandas_stats 直接从原始 df 计算，订单级 df[['revenue','cost']].corr()，"
        "品类级 df.groupby('category')[['revenue','cost']].sum().corr()；不要在 SQL 别名列上二次计算（pandas 的 df 不含 SQL 别名列）；"
        "结果表与结论中必须出现“相关”二字及相关系数值（订单级与品类级都给出）；\n"
        "   - 缺失占比 = 该列缺失数 ÷ 总行数（同时给出比例与百分比，如 0.09 / 9.00%）；说明缺失对均值的影响时，"
        "pandas 的 mean 默认忽略缺失值，可用 fillna(均值) 前后对比量化偏差；不要对字符串列求 mean；\n"
        "   - 异常波动检测：用 pandas_stats 直接基于原始 df，分别按 渠道(channel) × 自然周、渠道(channel) × 日、品类(category) × 自然周/日 汇总销售额"
        "（不能只做 月×品类 的粗粒度汇总，那样发现不了异常），计算 z-score=(x-均值)/标准差，取 |z-score| 最大的组合作为异常波动点；"
        "即使问题只提“各品类”，也必须检查渠道维度（渠道异常往往最显著）；order_date 为字符串，可用 pd.to_datetime(df['order_date']) 生成日期，"
        "用 dt.isocalendar().week 或日期区间划分自然周（周一至周日，ISO 周）；若用户说“9 月第 3 周”，按 ISO 周序号取落在该月的第 3 个自然周"
        "（如 2026-09-14 至 2026-09-20，即 W38）；result 必须是单个 DataFrame，列含 渠道/品类、周或日期（如 week_start='2026-09-14'、date='2026-09-15'）、"
        "销售额、z_score；折线图应对日或周的销售额序列绘制；结论中必须写明异常渠道、异常时间（具体日期 / 第几周 / 日期区间）及对应的异常周销售额与日峰值；\n"
        "   - 缺失值分析：csv_profiler 仅返回画像、不产生表格证据；需再用 pandas_stats 生成一张包含列名、缺失数量、缺失占比（百分比）的结果表作为证据，并在结论中指出缺失最多的列及对均值的影响。\n"
        "9. 图表工具优先使用 source_evidence_id + x_column + y_columns 从前序结果表直接取数："
        "source_evidence_id 必须是已有表格证据的 evidence_id；x_column 与 y_columns 必须与证据表的列名完全一致；"
        "绘图前需确保已有包含分类列与数值列的结果表证据。\n"
        "10. 高风险工具（如 data_export）调用并经人工审批执行成功后（观测 status=OK 且 summary 显示完成），不得再次调用；"
        "必须在 final_answer 中说明操作已完成，包含结果文件名、导出行数以及“已通过人工审批/经人工审批”等信息，"
        "并使用“完成/已成功/已导出”等明确措辞。\n"
        "11. 用户要求记住的偏好会被系统自动抽取，无需调用工具。\n\n"
        f"【可用工具】\n{tools_text}"
    )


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
    system = _react_system_prompt(tools_text)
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
            + "\n请只针对该步骤行动：若本步骤尚未产生成功的工具结果，调用最合适的一个工具；"
            "若已有成功的工具观测且信息足够，直接输出 action=null 并给出该步骤结论（包含关键数字与实体名称）。"
            "每个步骤通常只需 1 次工具调用 + 1 次结论。"
        )
    user_parts.append(_observations_block(history))
    if step_count >= max_steps:
        user_parts.append(
            f"【预算】已用推理步数 {step_count}/{max_steps}：这是最后一步，预算即将耗尽，"
            "禁止再调用工具——必须直接基于已有观测输出 action=null 与 final_answer（写出关键数字与结论）。"
        )
    else:
        user_parts.append(
            f"【预算】已用推理步数 {step_count}/{max_steps}。请输出下一步 JSON 决策；"
            "信息足够时立即 action=null 并给出 final_answer。"
        )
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
    max_subtasks = max(1, min(3, (int(max_steps) - 1) // 2))
    system = (
        "你是一个智能数据分析助手的规划器（Plan-and-Execute）。\n"
        "请把用户的分析任务拆解为 1~3 个有序子步骤，仅输出 JSON：\n"
        '{"objective": "任务目标", "steps": [{"title": "步骤标题", "goal": "该步骤要完成什么", "suggested_tool": "建议工具名或 null"}]}\n'
        "要求：\n"
        f"- 预算约束：规划本身消耗 1 个推理步，每个子步骤通常需要 2 个推理步（1 次工具调用 + 1 次结论），"
        f"执行阶段总预算为 {max_steps} 步，因此步骤数不得超过 {max_subtasks} 个（建议 2~3 个），否则后续步骤会被预算截断；\n"
        "- 每个步骤只对应一个明确的工具调用：优先用一次 sql_query 或 pandas_stats 完成多指标/多分组汇总"
        "（例如同时算出销售额、订单量、客单价、毛利率、增长率、相关系数或缺失占比），需要图表时最后一步用 chart_generator；\n"
        "- 绘图步骤必须排在产生结果表的步骤之后，其 goal 注明“使用前序表格证据的 evidence_id + x_column/y_columns 绘图”；\n"
        "- goal 要写明要产出的具体指标与分组维度（如按渠道、按品类、按会员等级、按日/周/月）；"
        "SQL 中字符串/日期字段需按【字段画像】的样例格式加单引号；\n"
        "- 指标口径：平均客单价 = 总销售额 ÷ 订单数 = SUM(revenue)/COUNT(DISTINCT order_id)（不是 ÷ 商品件数 quantity），结果表同时含总销售额、订单数、平均客单价；"
        "毛利率 = (销售额合计 − 成本合计) ÷ 销售额合计 × 100%；增长率 = (本期 − 上期) ÷ 上期 × 100%；\n"
        "- 复杂统计直接用 pandas_stats 基于原始 df（列名为字段画像中的原始列名，不是 SQL 别名）一步算完："
        "相关性用 Pearson 相关系数并同时给出订单级与品类级；缺失分析需先 csv_profiler 再 pandas_stats 产出缺失占比表；\n"
        "- 找出异常波动点类任务：步骤 goal 必须写明“按 渠道×周 与 渠道×日 汇总销售额并计算 z_score，找出 |z_score| 最大的异常渠道、异常周与异常日，"
        "结果表含 渠道、周/日期、销售额、z_score”（不要只写“按月、品类分组算 z_score”），并用 pandas_stats 一步完成，随后再用 chart_generator 绘制折线图。\n\n"
        f"【可用工具】\n{tools_text}"
    )
    user_parts = [
        _dataset_block(dataset_summary, table_name, columns),
        f"【用户任务】{query}",
        f"【预算】执行阶段最多 {max_steps} 个推理步（含规划本身 1 步，每个子步骤约 2 步），请把步骤数控制在 {max_subtasks} 个以内。",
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
    max_steps: int | None = None,
    steps_used: int | None = None,
) -> list[dict[str, str]]:
    remaining = None
    if max_steps is not None and steps_used is not None:
        remaining = max(1, int(max_steps) - int(steps_used))
    max_subtasks = 2 if remaining is None else max(1, min(2, (remaining - 1) // 2))
    budget_txt = ""
    if remaining is not None:
        budget_txt = (
            f"\n- 预算约束：剩余推理步数约 {remaining} 步；修订后的计划只保留 {max_subtasks} 个最关键步骤"
            "（每步约需 2 步：工具调用 + 结论），优先产出能直接回答问题所需的关键数值与图表，不要重复已成功的调用。\n"
        )
    system = (
        "你是智能数据分析助手的规划器（Replan）。前序计划中的某一步失败了或证据不足，"
        "请根据失败原因与已有观测调整剩余计划，仅输出 JSON：\n"
        '{"objective": "调整后的目标", "replan_reason": "为什么这样调整", "steps": [{"title": "步骤标题", "goal": "步骤目标", "suggested_tool": "建议工具名或 null"}]}\n'
        "要求：不要原样重复已失败的同一调用（先看观测中的失败原因与字段画像样例值，修正字段格式/取值/写法）；"
        "如字段不存在或数据为空，可改用 csv_profiler 核查字段/画像或按样例值格式重写查询后给出说明；\n"
        "- 新的步骤数控制在 1~2 个，每个步骤只对应一个明确的工具调用，goal 写明要产出的指标与分组；"
        "指标口径：平均客单价 = SUM(revenue)/COUNT(DISTINCT order_id)，毛利率 = (SUM(revenue)-SUM(cost))/SUM(revenue)×100%，"
        "相关系数/异常波动(z_score)/缺失占比等复杂统计用 pandas_stats 基于原始 df（不是 SQL 别名列）计算；\n"
        "- 若观测中已有足够证据，可只规划 1 个总结步骤（suggested_tool=null）；\n"
        "- 如被安全护栏拦截，不要尝试绕过。"
        + budget_txt
        + "\n\n"
        f"【可用工具】\n{tools_text}"
    )
    user_parts = [
        _dataset_block(dataset_summary, table_name, columns),
        f"【用户任务】{query}",
        f"【原计划】\n{json.dumps(previous_plan, ensure_ascii=False)}",
        f"【失败步骤】{failed_step_title}",
        f"【失败/证据不足原因】{replan_reason}",
        _observations_block(history),
    ]
    if remaining is not None:
        user_parts.append(
            f"【预算】已用 {steps_used}/{max_steps} 步，剩余约 {remaining} 步；修订后的计划最多 {max_subtasks} 个步骤。"
        )
    user_parts.append("请输出修订后的计划 JSON。")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def _successful_non_evidence_results(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """成功的、未产生表格/图表证据的工具调用（如 data_export、decimal_calculator、csv_profiler）。"""
    items: list[dict[str, Any]] = []
    for h in history or []:
        if not h.get("ok") or h.get("evidence_id"):
            continue
        data = h.get("data")
        detail: dict[str, Any] = {}
        if isinstance(data, dict):
            for k in (
                "format",
                "scope",
                "row_count",
                "filename",
                "artifact_path",
                "reason",
                "expression",
                "result",
                "chart_type",
                "title",
                "image_url",
                "description",
                "row_count_all",
                "missing_cells",
            ):
                if data.get(k) not in (None, "", []):
                    detail[k] = data.get(k)
        items.append(
            {
                "tool": h.get("tool"),
                "status": "OK",
                "summary": h.get("summary"),
                "detail": detail,
            }
        )
    return items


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
            rows = e.get("rows") or []
            item["rows_preview"] = rows[:30]
            if len(rows) > 30:
                item["rows_preview_truncated"] = True
        evidence_brief.append(item)
    system = (
        "你是智能数据分析助手的报告撰写器。表格与图表由系统从本地计算证据装配，"
        "你只负责撰写文字部分，必须输出 JSON：\n"
        '{"summary": "面向用户的结论摘要", "findings": [{"claim": "一条结论", "evidence_ids": ["引用的证据ID"]}], '
        '"limitations": ["局限性说明"]}\n'
        "硬性要求：\n"
        "1. findings 中的每一条都必须并只能引用【本地证据列表】里真实存在的 evidence_id；"
        "若确实没有任何证据，findings 用空数组。\n"
        "2. 所有数字必须与【本地证据列表】或【成功执行的非表格证据工具结果】一致，不得编造；"
        "summary 与 findings 要直接回答用户问题，写出关键数值与对应实体名称："
        "如总销售额/订单量/平均客单价、各渠道/品类/会员等级的名称与数值、缺失占比（百分比）、"
        "环比增长率、相关系数值、异常日期/第几周与对应销售额、图表标题与图表类型等，并覆盖所有关键分组，不要只写第一名或单个分组。\n"
        "3. summary 简洁中文，<=600 字；limitations 说明缺失值、被拦截操作、未产生证据等边界。\n"
        "4. 只有当失败调用列表中存在 error_type 为 security_blocked 或 hitl_rejected 的记录时，才可说明请求被安全护栏拦截或人工审批拒绝、"
        "未执行任何高危操作；若【成功执行的非表格证据工具结果】中有 status=OK 的高风险工具（例如 data_export 已通过人工审批并导出），"
        "必须如实写明该操作已成功完成，包含文件名、导出行数以及“人工审批/经人工审批”字样，"
        "使用“完成/已导出/已成功”等词，严禁称其被拦截、被拒绝或未执行。\n"
        "5. 若某条证据表的 row_count 为 0（空结果），不得据此编造数据，应在 limitations 中说明该查询未返回结果；"
        "若行数被截断，结论应基于已知行与汇总，不要推断不存在的细节。"
    )
    user_parts = [
        f"【用户问题】{query}",
        f"【执行过程最终回答（供参考）】{final_text[:3000]}",
        "【本地证据列表】\n" + json.dumps(evidence_brief, ensure_ascii=False, default=str)[:16000],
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
    success_non_evidence = _successful_non_evidence_results(history)
    if success_non_evidence:
        user_parts.append(
            "【成功执行的非表格证据工具结果（status=OK，已真实执行成功，必须如实写入报告，勿称被拦截）】\n"
            + json.dumps(success_non_evidence, ensure_ascii=False, default=str)[:3000]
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