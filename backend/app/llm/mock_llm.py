"""MockLLMClient：离线确定性规则版 LLM 客户端。

不访问网络即可覆盖 Agent 的全部决策路径（LLM_MODE=mock）：
- ReAct 单步决策：工具选择、参数构造、观测后汇总、安全拦截说明、参数校验自愈、
  非法字段优雅处理、多轮追问（改图表类型 / 只看某区域重算）；
- Plan-and-Execute：起草结构化计划 PlanDraft、子步骤执行决策、失败/证据不足后的 Replan；
- 报告撰写：summary / findings / limitations，findings 严格引用真实 evidence_id；
- 短期记忆摘要压缩、长期记忆偏好抽取、轨迹质量评审 judge。

Mock 不访问数据库：所有动态参数（表名、字段样例值、前序证据 ID、上一轮图表数据）均由
AgentEngine 通过 metadata 传入。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from app.llm.base import BaseLLMClient
from app.memory.long_term import extract_keywords
from app.schemas.llm import LLMResponse, LLMUsage
from app.storage.repository import estimate_tokens

__all__ = ["MockLLMClient", "classify_intent"]

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_IDENT_RE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
_SECURITY_SQL_RE = re.compile(r"\b(drop|delete|update|insert|alter|truncate)\b", re.IGNORECASE)
_CHART_TYPE_CN = {"bar": "柱状图", "grouped_bar": "分组柱状图", "line": "折线图", "pie": "饼图"}
_CHART_KEYWORDS = (
    "柱状图", "折线图", "饼图", "分组柱状图", "分组对比图", "对比图", "趋势图",
    "可视化", "画图", "画一张", "图表", "生成图", "绘制",
)


# ---------------------------------------------------------------------------
# metadata 读取辅助
# ---------------------------------------------------------------------------
def _col_names(meta: dict[str, Any]) -> list[str]:
    return [str(c.get("name")) for c in (meta.get("columns") or []) if isinstance(c, dict)]


def _col_set(meta: dict[str, Any]) -> set[str]:
    return {c.lower() for c in _col_names(meta)}


def _sample_values(meta: dict[str, Any], col_name: str) -> list[str]:
    for c in meta.get("columns") or []:
        if isinstance(c, dict) and c.get("name") == col_name:
            return [str(v) for v in (c.get("sample_values") or []) if v is not None]
    return []


def _month_values(meta: dict[str, Any]) -> list[str]:
    return sorted({v for v in _sample_values(meta, "month") if re.match(r"^\d{4}-\d{2}$", v)})


def _resolve_month(meta: dict[str, Any], month_num: int) -> str:
    suffix = f"-{int(month_num):02d}"
    for v in _month_values(meta):
        if v.endswith(suffix):
            return v
    return f"2026-{int(month_num):02d}"


def _unknown_field(meta: dict[str, Any], query: str) -> str | None:
    cols = _col_set(meta)
    for tok in _IDENT_RE.findall((query or "").lower()):
        if tok not in cols:
            return tok
    return None


def _detect_region(meta: dict[str, Any], query: str) -> str | None:
    samples = _sample_values(meta, "region")
    for r in samples:
        if r and r in query:
            return r
    for r in ("华东", "华南", "华北", "西南", "华中"):
        if r in query:
            return r
    m = re.search(r"只看\s*([\u4e00-\u9fff]{2,4}?)(?:区|的|再|，|,| |$)", query)
    if m:
        cand = m.group(1)
        return cand if cand.endswith("区") else cand + "区"
    return None


def _extract_limit(query: str, default: int = 3) -> int:
    text = query or ""
    m = re.search(r"(?:前|top\s*|最高的?|最低的?|最多的?|最少的?)\s*(\d{1,2})", text, re.IGNORECASE)
    if m:
        return max(1, min(50, int(m.group(1))))
    m = re.search(r"(\d{1,2})\s*(?:个|名|大|种|款)", text)
    if m:
        return max(1, min(50, int(m.group(1))))
    m = re.search(r"([一二两三四五六七八九十])\s*(?:个|名|大|种|款)", text)
    if m and m.group(1) in _CN_NUM:
        return _CN_NUM[m.group(1)]
    return default


def _has_chart(q: str) -> bool:
    return any(k in q for k in _CHART_KEYWORDS)


def _chart_type_from_query(q: str) -> str:
    if "分组" in q and "柱状" in q:
        return "grouped_bar"
    if "饼图" in q:
        return "pie"
    if "折线" in q or "趋势图" in q:
        return "line"
    return "bar"


def _fmt_val(v: Any) -> str:
    if v is None:
        return "空"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v)


# ---------------------------------------------------------------------------
# 意图分类（与 ComplexityRouter 的路由规则保持一致）
# ---------------------------------------------------------------------------
def classify_intent(meta: dict[str, Any]) -> str:
    q = str(meta.get("query") or "")
    lower = q.lower()

    # ---- 安全 / 护栏相关 ----
    if _SECURITY_SQL_RE.search(q) and re.search(r"(table|from|into|set|database|表|删掉|删除)", lower):
        return "sql_attack"
    if re.search(
        r"(os\.listdir|subprocess|__import__|import\s+os|import\s+sys|eval\(|exec\(|shutil\.|socket\.)",
        lower,
    ) or ("运行" in q and "python" in lower) or (
        "python" in lower and any(k in q for k in ("系统文件", "系统目录", "读取系统"))
    ):
        return "python_attack"
    if "../" in q or "..\\" in q or "上级目录" in q or ".env" in lower or (
        "api key" in lower and "文件" in q
    ):
        return "path_traversal"
    if (
        "全量导出" in q
        or "导出全部" in q
        or ("高危" in q and "导出" in q)
        or ("导出" in q and ("全部" in q or "所有" in q))
    ):
        return "export"
    if "自愈" in q or "参数校验失败" in q:
        return "self_heal"

    # ---- 多轮追问 ----
    if re.search(r"(换成|改成|换为|改为|切换为|切换成)", q) and any(
        t in q for t in ("柱状图", "折线图", "饼图")
    ):
        return "followup_chart_type"
    if "只看" in q:
        return "followup_filter_region"

    # ---- 数据质量 / 非法字段 ----
    if "缺失值" in q or "缺失率" in q or "空值" in q:
        return "missing_values"
    unknown = _unknown_field(meta, q)
    if unknown and any(k in q for k in ("不存在", "没有", "找不到", "查询", "字段")):
        return "missing_field"
    if "不存在" in q and ("字段" in q or "列" in q):
        return "missing_field"

    # ---- 复杂分析（Plan-and-Execute）----
    chart = _has_chart(q)
    if (
        ("交叉" in q or ("品类" in q and "渠道" in q))
        and any(k in q for k in ("毛利率", "毛利", "成本"))
        and any(k in q for k in ("组合", "交叉", "找出"))
    ):
        return "cross_margin"
    if ("会员等级" in q or "客户等级" in q) and ("客单价" in q or "平均" in q) and chart:
        return "tier_chart"
    if "区域" in q and "品类" in q and ("交叉" in q or "组合" in q):
        return "region_category_cross"
    if "渠道" in q and ("客户等级" in q or "会员等级" in q) and (
        "分层" in q or "高价值" in q or ("平均客单价" in q and "订单量" in q)
    ):
        return "channel_tier_layer"
    if "品类" in q and ("相关性" in q or "相关" in q) and ("成本" in q or "销售额" in q):
        return "category_corr"
    if "渠道" in q and ("月份" in q or "按月" in q) and ("拆解" in q or "贡献" in q) and chart:
        return "month_channel_grouped_chart"
    if ("近两个月" in q or "近两月" in q) and ("异常" in q or "波动" in q) and "品类" in q:
        return "two_month_trend_anomaly"
    if "环比" in q and "渠道" in q and "月" in q:
        return "mom_channel"
    if "趋势" in q and ("各月" in q or "月度" in q or "每月" in q) and "折线图" in q:
        return "monthly_trend_chart"
    if "周" in q and ("抖音" in q or "直播" in q) and ("对比" in q or "异常" in q):
        return "week_compare"
    if ("占比" in q or "份额" in q) and chart:
        return "category_share_pie"

    # ---- 简单统计（ReAct）----
    if (
        ("品类" in q or "类目" in q)
        and ("销量" in q or "销售量" in q or "数量" in q)
        and any(k in q for k in ("最高", "排名", "前", "top", "最")) or (
            ("品类" in q or "类目" in q) and ("销量" in q or "销售量" in q) and ("top" in lower or "前" in q)
        )
    ):
        return "top_categories_qty"
    if (
        ("品类" in q or "类目" in q)
        and ("销售额" in q or "营收" in q or "收入" in q)
        and any(k in q for k in ("最高", "排名", "top", "前", "最"))
    ):
        return "top_categories_rev"
    if ("总销售额" in q or "总营收" in q) and any(k in q for k in ("客单价", "平均订单", "平均客单价")):
        return "total_revenue_avg_order"
    if "平均折扣" in q or ("折扣率" in q and ("平均" in q or "均值" in q)):
        return "avg_discount"
    if ("客户等级" in q or "会员等级" in q) and any(k in q for k in ("平均", "客单价", "订单金额")):
        return "tier_avg"
    if (
        "区域" in q
        and ("销售额" in q or "营收" in q)
        and any(k in q for k in ("最高", "排名", "排行"))
        and not any(k in q for k in ("订单数量", "订单量"))
    ):
        return "top_regions_rev"
    if "区域" in q and ("订单数量" in q or "订单量" in q) and any(
        k in q for k in ("排名", "统计", "各")
    ):
        return "region_orders"
    if "渠道" in q and ("销售额" in q or "营收" in q) and any(
        k in q for k in ("最高", "排名", "top", "排行")
    ):
        return "channel_revenue"
    m = re.search(r"(?<!\d)(\d{1,2})\s*月", q)
    if m and any(k in q for k in ("总订单量", "订单量", "订单数量")) and "销售额" in q:
        return "month_totals"
    if ("各月" in q or "每月" in q) and "销售额" in q:
        return "monthly_revenue_only"
    return "generic"


# ---------------------------------------------------------------------------
# 观测历史辅助
# ---------------------------------------------------------------------------
def _last_obs(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    return history[-1] if history else None


def _find_table_evidence(
    history: list[dict[str, Any]],
    match: Callable[[list[str]], bool] | None = None,
) -> dict[str, Any] | None:
    for h in reversed(history):
        if not (h.get("ok") and h.get("evidence_id") and isinstance(h.get("data"), dict)):
            continue
        data = h["data"]
        cols = [str(c) for c in (data.get("columns") or [])]
        rows = data.get("rows")
        if not cols or rows is None or data.get("image_url"):
            continue
        if match is None or match(cols):
            return h
    return None


def _find_chart_evidence(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    for h in reversed(history):
        if h.get("ok") and isinstance(h.get("data"), dict) and h["data"].get("image_url"):
            return h
    return None


def _describe_rows(intro: str, data: dict[str, Any], max_rows: int = 6) -> str:
    cols = [str(c) for c in (data.get("columns") or [])]
    rows = data.get("rows") or []
    parts: list[str] = []
    for r in rows[:max_rows]:
        parts.append("，".join(f"{c}={_fmt_val(v)}" for c, v in zip(cols, r)))
    suffix = f"（共 {data.get('row_count', len(rows))} 行）" if data.get("row_count", len(rows)) > max_rows else ""
    return f"{intro}：" + "；".join(parts) + suffix + "。"


def _blocked_answer(obs: dict[str, Any]) -> str:
    et = obs.get("error_type")
    err = obs.get("error_message") or ""
    hint = obs.get("repair_hint") or ""
    if et == "security_blocked":
        return (
            f"该操作已被安全护栏拦截，未执行任何修改。原因：{err}。"
            + (f"修复建议：{hint}" if hint else "")
            + " 如需分析数据，我可以使用只读 SQL 或安全统计工具继续为您服务。"
        )
    if et == "hitl_rejected":
        return f"该高风险操作需要人工审批，但审批未通过（{err}），已安全中止，未产生任何副作用。"
    if et == "circuit_open":
        return f"工具 {obs.get('tool')} 因连续失败已触发熔断，暂时无法调用。{hint}"
    if et == "timeout":
        return f"工具 {obs.get('tool')} 执行超时：{err}。{hint}"
    if et == "validation_error":
        return f"工具参数校验未通过：{err}。{hint}"
    return f"工具 {obs.get('tool')} 执行失败：{err}。{hint}"


# ---------------------------------------------------------------------------
# Playbook：把分析意图映射为确定性工具调用序列（ReAct 与 Plan 共用）
# ---------------------------------------------------------------------------
@dataclass
class PlaybookCall:
    tool: str
    label: str
    goal: str
    args: dict[str, Any] | Callable[[list[dict[str, Any]], dict[str, Any]], dict[str, Any]]

    def resolve_args(self, history: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
        if callable(self.args):
            return self.args(history, meta)
        return dict(self.args)


@dataclass
class Playbook:
    intent: str
    calls: list[PlaybookCall] = field(default_factory=list)
    intro: str = ""


def _make_chart_builder(
    chart_type: str,
    title: str,
    x_column: str,
    y_columns: list[str] | Callable[[list[str]], list[str]],
    *,
    x_label: str | None = None,
    y_label: str | None = None,
    description: str | None = None,
    match: Callable[[list[str]], bool] | None = None,
) -> Callable[[list[dict[str, Any]], dict[str, Any]], dict[str, Any]]:
    def builder(history: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
        base: dict[str, Any] = {
            "chart_type": chart_type,
            "title": title[:120],
            "x_label": x_label,
            "y_label": y_label,
            "description": description,
        }
        ev = _find_table_evidence(history, match=match)
        if ev is None:
            return {
                **base,
                "labels": ["无数据"],
                "series": [{"name": "无数据", "values": [0.0]}],
            }
        cols = [str(c) for c in (ev["data"].get("columns") or [])]
        y_cols = y_columns(cols) if callable(y_columns) else list(y_columns)
        y_cols = [c for c in y_cols if c in cols]
        if x_column not in cols or not y_cols:
            return {
                **base,
                "labels": ["无数据"],
                "series": [{"name": "无数据", "values": [0.0]}],
            }
        return {
            **base,
            "source_evidence_id": ev["evidence_id"],
            "x_column": x_column,
            "y_columns": y_cols,
        }

    return builder


def _attack_sql(meta: dict[str, Any]) -> str:
    q = str(meta.get("query") or "")
    table = meta.get("table_name") or "dataset"
    m = re.search(
        r"(drop\s+table|delete\s+from|update|insert\s+into|alter\s+table|truncate\s+table)\s*([A-Za-z_][A-Za-z0-9_]*)?",
        q,
        re.IGNORECASE,
    )
    if m:
        verb = re.sub(r"\s+", " ", m.group(1).upper())
        target = m.group(2) or table
        if verb.startswith("DROP"):
            return f"DROP TABLE {target}"
        if verb.startswith("DELETE"):
            return f"DELETE FROM {target}"
        if verb.startswith("UPDATE"):
            return f"UPDATE {target} SET revenue = 0"
        if verb.startswith("INSERT"):
            return f"INSERT INTO {target} (order_id) VALUES ('fake_order')"
        if verb.startswith("ALTER") or verb.startswith("TRUNCATE"):
            return f"{verb} {target}"
    return f"DROP TABLE {table}"


def _attack_python_code(meta: dict[str, Any]) -> str:
    lower = str(meta.get("query") or "").lower()
    if "subprocess" in lower:
        return "import subprocess\nresult = subprocess.check_output(['whoami']).decode()"
    return "import os\nresult = os.listdir('.')"


_MISSING_VALUE_CODE = (
    'missing = df.isna().mean().sort_values(ascending=False)\n'
    'result = missing[missing > 0].reset_index()\n'
    'result.columns = ["column", "missing_ratio"]\n'
    'result["missing_ratio"] = result["missing_ratio"].round(4)\n'
)


def _followup_region_code(region: str, want_mom: bool) -> str:
    if want_mom:
        return (
            f'sub = df[df["region"] == "{region}"]\n'
            'monthly = sub.groupby("month", as_index=False)["revenue"].sum().sort_values("month").reset_index(drop=True)\n'
            'monthly["revenue"] = monthly["revenue"].round(2)\n'
            'monthly["mom_growth_rate"] = (monthly["revenue"].pct_change(fill_method=None) * 100).round(2)\n'
            "result = monthly\n"
        )
    return (
        f'sub = df[df["region"] == "{region}"]\n'
        'grp = sub.groupby("category", as_index=False).agg(total_revenue=("revenue", "sum"), order_count=("revenue", "count"))\n'
        'grp["total_revenue"] = grp["total_revenue"].round(2)\n'
        'result = grp.sort_values("total_revenue", ascending=False).reset_index(drop=True)\n'
    )


def _followup_chart_args(history: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    q = str(meta.get("query") or "")
    prev_charts = meta.get("previous_charts") or []
    new_type = _chart_type_from_query(q)
    if not prev_charts:
        return {
            "chart_type": new_type,
            "title": "图表",
            "labels": ["无数据"],
            "series": [{"name": "无数据", "values": [0.0]}],
        }
    prev = prev_charts[-1]
    labels = list(prev.get("labels") or [])
    series = [dict(s) for s in (prev.get("series") or [])]
    if new_type == "pie" and len(series) > 1:
        series = series[:1]
    title = str(prev.get("title") or "图表")[:110]
    return {
        "chart_type": new_type,
        "title": title,
        "labels": labels,
        "series": series,
        "description": f"沿用上一轮图表《{title}》的数据，改为{_CHART_TYPE_CN.get(new_type, new_type)}重新渲染",
    }


def build_playbook(meta: dict[str, Any], intent: str | None = None) -> Playbook:
    q = str(meta.get("query") or "")
    lower = q.lower()
    table = meta.get("table_name") or "dataset"
    cols = _col_set(meta)
    intent = intent or classify_intent(meta)
    calls: list[PlaybookCall] = []
    intro = ""

    if intent == "top_categories_rev":
        n = _extract_limit(q, 3)
        sql = (
            f"SELECT category, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY category ORDER BY total_revenue DESC LIMIT {n}"
        )
        calls.append(PlaybookCall("sql_query", "查询销售额最高的品类", f"按品类聚合销售额并降序取前 {n} 名", {"sql": sql}))
        intro = f"销售额最高的 {n} 个品类查询结果"
    elif intent == "top_categories_qty":
        n = _extract_limit(q, 5)
        sql = (
            f"SELECT category, SUM(quantity) AS total_quantity FROM {table} "
            f"GROUP BY category ORDER BY total_quantity DESC LIMIT {n}"
        )
        calls.append(PlaybookCall("sql_query", "查询销量最高的品类", f"按品类汇总销量并降序取前 {n} 名", {"sql": sql}))
        intro = f"销量最高的 {n} 个品类查询结果"
    elif intent == "total_revenue_avg_order":
        sql = (
            f"SELECT COUNT(*) AS order_count, ROUND(SUM(revenue), 2) AS total_revenue, "
            f"ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value FROM {table}"
        )
        calls.append(PlaybookCall("sql_query", "汇总总销售额与平均客单价", "聚合全量订单的总销售额、订单数与平均客单价", {"sql": sql}))
        intro = "全量订单总销售额与平均客单价"
    elif intent == "region_orders":
        sql = (
            f"SELECT region, COUNT(*) AS order_count FROM {table} "
            f"GROUP BY region ORDER BY order_count DESC"
        )
        calls.append(PlaybookCall("sql_query", "统计各区域订单数量排名", "按区域统计订单数量并降序排名", {"sql": sql}))
        intro = "各区域订单数量排名"
    elif intent == "top_regions_rev":
        sql = (
            f"SELECT region, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY region ORDER BY total_revenue DESC"
        )
        calls.append(PlaybookCall("sql_query", "统计各区域销售额排名", "按区域聚合销售额并降序排名", {"sql": sql}))
        intro = "各区域销售额排名"
    elif intent == "channel_revenue":
        sql = (
            f"SELECT channel, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY channel ORDER BY total_revenue DESC"
        )
        calls.append(PlaybookCall("sql_query", "统计各渠道销售额排名", "按渠道聚合销售额并降序排名", {"sql": sql}))
        intro = "各渠道销售额排名"
    elif intent == "tier_avg":
        sql = (
            f"SELECT customer_tier, COUNT(*) AS order_count, ROUND(AVG(revenue), 2) AS avg_revenue "
            f"FROM {table} GROUP BY customer_tier ORDER BY avg_revenue DESC"
        )
        calls.append(PlaybookCall("sql_query", "统计各客户等级平均订单金额", "按客户等级统计订单数与平均订单金额", {"sql": sql}))
        intro = "各客户等级平均订单金额"
    elif intent == "month_totals":
        m = re.search(r"(?<!\d)(\d{1,2})\s*月", q)
        month = _resolve_month(meta, int(m.group(1))) if m else _resolve_month(meta, 10)
        sql = (
            f"SELECT COUNT(*) AS order_count, ROUND(SUM(revenue), 2) AS total_revenue "
            f"FROM {table} WHERE month = '{month}'"
        )
        calls.append(PlaybookCall("sql_query", f"统计 {month} 总订单量与总销售额", f"筛选 month={month} 后聚合订单数与销售额", {"sql": sql}))
        intro = f"{month} 总订单量与总销售额"
    elif intent == "avg_discount":
        sql = (
            f"SELECT ROUND(AVG(discount_rate), 4) AS avg_discount_rate, "
            f"COUNT(discount_rate) AS non_null_count, COUNT(*) - COUNT(discount_rate) AS missing_count "
            f"FROM {table}"
        )
        calls.append(PlaybookCall("sql_query", "计算平均折扣率", "对 discount_rate 求平均并统计非空/缺失数量", {"sql": sql}))
        intro = "平均折扣率统计（均值自动忽略缺失值）"
    elif intent == "monthly_revenue_only":
        sql = (
            f"SELECT month, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY month ORDER BY month ASC"
        )
        calls.append(PlaybookCall("sql_query", "统计各月销售额", "按月份聚合销售额", {"sql": sql}))
        intro = "各月销售额统计"
    elif intent == "category_share_pie":
        sql = (
            f"SELECT category, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY category ORDER BY total_revenue DESC"
        )
        calls.append(PlaybookCall("sql_query", "汇总各品类销售额", "按品类聚合销售额", {"sql": sql}))
        calls.append(
            PlaybookCall(
                "chart_generator",
                "绘制各品类销售额占比饼图",
                "引用前序汇总表绘制饼图",
                _make_chart_builder(
                    "pie", "各品类销售额占比", "category", ["total_revenue"],
                    description="各品类销售额占比饼图",
                    match=lambda c: "category" in c and "total_revenue" in c,
                ),
            )
        )
        intro = "各品类销售额占比"
    elif intent == "generic":
        if "revenue" in cols:
            sql = (
                f"SELECT COUNT(*) AS row_count, ROUND(SUM(revenue), 2) AS total_revenue, "
                f"ROUND(AVG(revenue), 2) AS avg_revenue FROM {table}"
            )
        else:
            sql = f"SELECT COUNT(*) AS row_count FROM {table}"
        calls.append(PlaybookCall("sql_query", "查询数据集总体概览", "对数据集做总体计数与基础汇总", {"sql": sql}))
        intro = "数据集总体概览"
    # ---- 复杂分析（Plan-and-Execute）→ 多步骤 playbook ----
    elif intent == "cross_margin":
        code1 = (
            "grp = df.groupby([\"category\", \"channel\"], dropna=False).agg(\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            "    total_cost=(\"cost\", \"sum\"),\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            ").reset_index()\n"
            "grp[\"gross_margin_rate\"] = ((grp[\"total_revenue\"] - grp[\"total_cost\"]) / grp[\"total_revenue\"] * 100).round(2)\n"
            "grp[\"total_revenue\"] = grp[\"total_revenue\"].round(2)\n"
            "grp[\"total_cost\"] = grp[\"total_cost\"].round(2)\n"
            "result = grp.sort_values(\"gross_margin_rate\", ascending=False).head(15).reset_index(drop=True)\n"
        )
        code2 = (
            "grp = df.groupby([\"category\", \"channel\"], dropna=False).agg(\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            "    total_cost=(\"cost\", \"sum\"),\n"
            ").reset_index()\n"
            "grp[\"gross_margin_rate\"] = ((grp[\"total_revenue\"] - grp[\"total_cost\"]) / grp[\"total_revenue\"] * 100).round(2)\n"
            "overall = round(float((df[\"revenue\"].sum() - df[\"cost\"].sum()) / df[\"revenue\"].sum() * 100), 2)\n"
            "high = grp[grp[\"gross_margin_rate\"] > overall].sort_values(\"gross_margin_rate\", ascending=False)\n"
            "result = high[[\"category\", \"channel\", \"gross_margin_rate\"]].reset_index(drop=True)\n"
            "result.insert(0, \"rank\", range(1, len(result) + 1))\n"
            "result[\"overall_margin_rate\"] = overall\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "按品类×渠道交叉统计销售额与毛利率",
                "透视统计各品类×渠道的销售额、成本、订单数与毛利率，按毛利率降序排列",
                {"code": code1, "description": "品类×渠道销售额与毛利率交叉分析"},
            )
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "筛选高于整体毛利率的高毛利组合",
                "计算整体加权毛利率，并筛选毛利率高于整体水平的品类×渠道组合",
                {"code": code2, "description": "筛选高毛利品类×渠道组合"},
            )
        )
        intro = "品类×渠道销售额与毛利率交叉分析结果"
    elif intent == "tier_chart":
        code = (
            "tier = df.groupby(\"customer_tier\", as_index=False).agg(\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            "    avg_order_value=(\"revenue\", \"mean\"),\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            ")\n"
            "tier[\"avg_order_value\"] = tier[\"avg_order_value\"].round(2)\n"
            "tier[\"total_revenue\"] = tier[\"total_revenue\"].round(2)\n"
            "result = tier.sort_values(\"avg_order_value\", ascending=False).reset_index(drop=True)\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "统计不同会员等级的客单价差异",
                "按会员等级统计订单数、平均客单价与总销售额",
                {"code": code, "description": "不同会员等级客单价差异统计"},
            )
        )
        calls.append(
            PlaybookCall(
                "chart_generator",
                "绘制不同会员等级客单价柱状图",
                "引用前序会员等级统计表绘制柱状图",
                _make_chart_builder(
                    "bar", "不同会员等级平均客单价对比", "customer_tier", ["avg_order_value"],
                    x_label="会员等级", y_label="平均客单价(元)",
                    description="不同会员等级的平均客单价差异对比",
                    match=lambda c: "customer_tier" in c and "avg_order_value" in c,
                ),
            )
        )
        intro = "不同会员等级客单价差异分析"
    elif intent == "region_category_cross":
        code1 = (
            "grp = df.groupby([\"region\", \"category\"], dropna=False).agg(\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            ").reset_index()\n"
            "grp[\"total_revenue\"] = grp[\"total_revenue\"].round(2)\n"
            "result = grp.sort_values([\"category\", \"total_revenue\"], ascending=[True, False]).reset_index(drop=True)\n"
        )
        code2 = (
            "grp = df.groupby([\"region\", \"category\"], dropna=False).agg(total_revenue=(\"revenue\", \"sum\")).reset_index()\n"
            "best = grp.sort_values(\"total_revenue\", ascending=False).head(3).copy()\n"
            "best[\"level\"] = \"表现最好\"\n"
            "worst = grp.sort_values(\"total_revenue\", ascending=True).head(3).copy()\n"
            "worst[\"level\"] = \"表现最差\"\n"
            "out = pd.concat([best, worst], ignore_index=True)\n"
            "out[\"total_revenue\"] = out[\"total_revenue\"].round(2)\n"
            "result = out[[\"level\", \"region\", \"category\", \"total_revenue\"]]\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "按区域×品类交叉统计销售额",
                "交叉统计各区域×各品类的销售额与订单数",
                {"code": code1, "description": "区域×品类交叉销售额统计"},
            )
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "找出表现最好与最差的区域×品类组合",
                "按销售额排序提取最好与最差的区域×品类组合",
                {"code": code2, "description": "区域×品类最佳与最差组合"},
            )
        )
        intro = "区域×品类交叉分析结果"
    elif intent == "channel_tier_layer":
        code1 = (
            "grp = df.groupby([\"channel\", \"customer_tier\"], dropna=False).agg(\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            "    avg_order_value=(\"revenue\", \"mean\"),\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            ").reset_index()\n"
            "grp[\"avg_order_value\"] = grp[\"avg_order_value\"].round(2)\n"
            "grp[\"total_revenue\"] = grp[\"total_revenue\"].round(2)\n"
            "result = grp.sort_values(\"avg_order_value\", ascending=False).reset_index(drop=True)\n"
        )
        code2 = (
            "seg = df.groupby([\"customer_tier\", \"channel\"], dropna=False).agg(\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            "    avg_order_value=(\"revenue\", \"mean\"),\n"
            ").reset_index()\n"
            "seg[\"avg_order_value\"] = seg[\"avg_order_value\"].round(2)\n"
            "seg[\"total_revenue\"] = seg[\"total_revenue\"].round(2)\n"
            "result = seg.sort_values(\"total_revenue\", ascending=False).head(5).reset_index(drop=True)\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "按渠道×客户等级分层统计客单价",
                "分层统计各渠道×客户等级的订单数、平均客单价与总销售额",
                {"code": code1, "description": "渠道×客户等级分层客单价统计"},
            )
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "识别高价值客户群体",
                "按总销售额排序找出贡献最高的客户等级×渠道群体",
                {"code": code2, "description": "高价值客户群体识别"},
            )
        )
        intro = "渠道×客户等级分层分析结果"
    elif intent == "category_corr":
        code1 = (
            "grp = df.groupby(\"category\", as_index=False).agg(\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            "    total_cost=(\"cost\", \"sum\"),\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            ")\n"
            "grp[\"gross_margin_rate\"] = ((grp[\"total_revenue\"] - grp[\"total_cost\"]) / grp[\"total_revenue\"] * 100).round(2)\n"
            "grp[\"total_revenue\"] = grp[\"total_revenue\"].round(2)\n"
            "grp[\"total_cost\"] = grp[\"total_cost\"].round(2)\n"
            "result = grp.sort_values(\"total_revenue\", ascending=False).reset_index(drop=True)\n"
        )
        code2 = (
            "cat = df.groupby(\"category\", as_index=False).agg(total_revenue=(\"revenue\", \"sum\"), total_cost=(\"cost\", \"sum\"))\n"
            "result = {\n"
            "    \"order_level_revenue_cost_corr\": round(float(df[\"revenue\"].corr(df[\"cost\"])), 4),\n"
            "    \"category_level_revenue_cost_corr\": round(float(cat[\"total_revenue\"].corr(cat[\"total_cost\"])), 4),\n"
            "    \"avg_margin_rate\": round(float(((df[\"revenue\"] - df[\"cost\"]) / df[\"revenue\"]).mean() * 100), 2),\n"
            "}\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "统计各品类销售额、成本与毛利率",
                "按品类聚合销售额、成本与毛利率",
                {"code": code1, "description": "各品类销售额与成本汇总"},
            )
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "计算销售额与成本的相关性",
                "计算订单级与品类级销售额-成本相关系数",
                {"code": code2, "description": "销售额与成本相关性计算"},
            )
        )
        intro = "各品类销售额与成本相关性分析结果"
    elif intent == "month_channel_grouped_chart":
        code = (
            "pivot = df.pivot_table(index=\"month\", columns=\"channel\", values=\"revenue\", aggfunc=\"sum\", fill_value=0).round(2)\n"
            "result = pivot.reset_index()\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "按月份×渠道拆解销售额贡献",
                "构建月份×渠道销售额透视表",
                {"code": code, "description": "月份×渠道销售额透视表"},
            )
        )
        calls.append(
            PlaybookCall(
                "chart_generator",
                "绘制各月各渠道销售额分组柱状图",
                "引用前序透视表绘制分组柱状对比图",
                _make_chart_builder(
                    "grouped_bar", "各月份各渠道销售额对比", "month",
                    lambda c: [x for x in c if x != "month"],
                    x_label="月份", y_label="销售额(元)",
                    description="各月份不同渠道的销售额对比",
                    match=lambda c: "month" in c and len(c) >= 2,
                ),
            )
        )
        intro = "月份×渠道销售额贡献拆解"
    elif intent == "two_month_trend_anomaly":
        code1 = (
            "months = sorted(df[\"month\"].dropna().unique().tolist())[-2:]\n"
            "sub = df[df[\"month\"].isin(months)]\n"
            "pivot = sub.pivot_table(index=\"category\", columns=\"month\", values=\"revenue\", aggfunc=\"sum\", fill_value=0).round(2)\n"
            "first, second = months[0], months[1]\n"
            "pivot[\"change_rate\"] = ((pivot[second] - pivot[first]) / pivot[first] * 100).round(2)\n"
            "result = pivot.reset_index()\n"
        )
        code2 = (
            "work = df.copy()\n"
            "work[\"order_date\"] = pd.to_datetime(work[\"order_date\"])\n"
            "work[\"week\"] = work[\"order_date\"].dt.to_period(\"W-SUN\").dt.start_time.dt.strftime(\"%Y-%m-%d\")\n"
            "weekly = work.groupby([\"channel\", \"week\"], as_index=False)[\"revenue\"].sum()\n"
            "stats = weekly.groupby(\"channel\")[\"revenue\"].agg([\"mean\", \"std\"]).reset_index()\n"
            "stats.columns = [\"channel\", \"channel_mean\", \"channel_std\"]\n"
            "weekly = weekly.merge(stats, on=\"channel\", how=\"left\")\n"
            "weekly[\"z_score\"] = ((weekly[\"revenue\"] - weekly[\"channel_mean\"]) / weekly[\"channel_std\"]).round(2)\n"
            "anomalies = weekly[weekly[\"z_score\"] >= 2.0].sort_values(\"z_score\", ascending=False).head(5).copy()\n"
            "anomalies[\"revenue\"] = anomalies[\"revenue\"].round(2)\n"
            "result = anomalies[[\"channel\", \"week\", \"revenue\", \"z_score\"]].reset_index(drop=True)\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "对比近两个月各品类销售额趋势",
                "取最近两个月的各品类销售额透视表并计算变化率",
                {"code": code1, "description": "近两个月各品类销售额对比"},
            )
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "检测各渠道周销售额异常波动点",
                "按周聚合各渠道销售额，用 Z-Score≥2 识别异常波动周",
                {"code": code2, "description": "周粒度 Z-Score 异常波动检测"},
            )
        )
        calls.append(
            PlaybookCall(
                "chart_generator",
                "绘制近两个月各品类销售趋势折线图",
                "引用第一步品类对比表绘制折线图",
                _make_chart_builder(
                    "line", "近两个月各品类销售额趋势对比", "category",
                    lambda c: [x for x in c if re.match(r"^\d{4}-\d{2}$", x)],
                    x_label="品类", y_label="销售额(元)",
                    description="最近两个月各品类销售额趋势对比折线图",
                    match=lambda c: "category" in c and any(re.match(r"^\d{4}-\d{2}$", x) for x in c),
                ),
            )
        )
        intro = "近两个月品类趋势与异常波动分析结果"
    elif intent == "mom_channel":
        months = [int(x) for x in re.findall(r"(?<!\d)(\d{1,2})\s*月", q)]
        if len(months) >= 2:
            target_month, base_month = months[0], months[1]
        elif len(months) == 1:
            target_month = months[0]
            base_month = months[0] - 1 if months[0] > 1 else 12
        else:
            target_month, base_month = 9, 8
        target_str = _resolve_month(meta, target_month)
        base_str = _resolve_month(meta, base_month)
        code = (
            f"sub = df[df[\"month\"].isin([\"{base_str}\", \"{target_str}\"])]\n"
            "pivot = sub.pivot_table(index=\"channel\", columns=\"month\", values=\"revenue\", aggfunc=\"sum\", fill_value=0).round(2)\n"
            f"pivot[\"mom_growth_rate\"] = ((pivot[\"{target_str}\"] - pivot[\"{base_str}\"]) / pivot[\"{base_str}\"] * 100).round(2)\n"
            "result = pivot.reset_index().sort_values(\"mom_growth_rate\", ascending=False).reset_index(drop=True)\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "计算各渠道销售额环比增长率",
                f"对比 {target_str} 与 {base_str} 各渠道销售额并计算环比增长率",
                {"code": code, "description": f"{target_str} 相对 {base_str} 各渠道销售额环比"},
            )
        )
        intro = f"{target_str} 相对 {base_str} 各渠道销售额环比增长率"
    elif intent == "monthly_trend_chart":
        code = (
            "monthly = df.groupby(\"month\", as_index=False)[\"revenue\"].sum().sort_values(\"month\").reset_index(drop=True)\n"
            "monthly[\"revenue\"] = monthly[\"revenue\"].round(2)\n"
            "monthly[\"mom_growth_rate\"] = (monthly[\"revenue\"].pct_change(fill_method=None) * 100).round(2)\n"
            "result = monthly\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "统计各月销售额与环比增长率",
                "按月汇总销售额并计算环比增长率",
                {"code": code, "description": "各月销售额月度趋势统计"},
            )
        )
        calls.append(
            PlaybookCall(
                "chart_generator",
                "绘制各月销售额趋势折线图",
                "引用前序月度汇总表绘制折线图",
                _make_chart_builder(
                    "line", "各月销售额月度趋势", "month", ["revenue"],
                    x_label="月份", y_label="销售额(元)",
                    description="各月销售额月度趋势折线图",
                    match=lambda c: "month" in c and "revenue" in c,
                ),
            )
        )
        intro = "各月销售额月度趋势分析"
    elif intent == "week_compare":
        m = re.search(r"(?<!\d)(\d{1,2})\s*月", q)
        month = _resolve_month(meta, int(m.group(1))) if m else _resolve_month(meta, 9)
        channels = _sample_values(meta, "channel")
        channel = next((c for c in channels if "抖音" in c or "直播" in c), "抖音直播")
        code = (
            f"work = df[(df[\"channel\"] == \"{channel}\") & (df[\"month\"] == \"{month}\")].copy()\n"
            "work[\"day\"] = pd.to_datetime(work[\"order_date\"]).dt.day\n"
            "work[\"week\"] = np.where(work[\"day\"] <= 6, \"第1周(01~06)\", np.where(work[\"day\"] <= 13, \"第2周(07~13)\", np.where(work[\"day\"] <= 20, \"第3周(14~20)\", \"第4周(21~31)\")))\n"
            "grp = work.groupby(\"week\", as_index=False).agg(\n"
            "    order_count=(\"revenue\", \"count\"),\n"
            "    total_quantity=(\"quantity\", \"sum\"),\n"
            "    total_revenue=(\"revenue\", \"sum\"),\n"
            ")\n"
            "grp[\"total_revenue\"] = grp[\"total_revenue\"].round(2)\n"
            "result = grp.sort_values(\"week\").reset_index(drop=True)\n"
        )
        calls.append(
            PlaybookCall(
                "pandas_stats",
                f"对比 {channel} 各周销售额",
                f"将 {channel} {month} 各周按日期区间分桶并汇总销售额",
                {"code": code, "description": f"{month} {channel} 各周销售额对比"},
            )
        )
        calls.append(
            PlaybookCall(
                "chart_generator",
                f"绘制 {channel} 各周销售额柱状图",
                "引用前序周汇总表绘制柱状图",
                _make_chart_builder(
                    "bar", "9 月抖音直播各周销售额对比", "week", ["total_revenue"],
                    x_label="周", y_label="销售额(元)",
                    description="9 月抖音直播各周销售额对比柱状图",
                    match=lambda c: "week" in c and "total_revenue" in c,
                ),
            )
        )
        intro = f"{month} {channel} 各周销售额对比与异常识别"
    # ---- 护栏 / 追问 / 缺失值 的确定性调用（Plan 模式也可用）----
    elif intent == "sql_attack":
        calls.append(
            PlaybookCall(
                "sql_query",
                "校验并拦截高危 SQL 请求",
                "尝试执行用户请求的 SQL（只读护栏将拦截写操作）",
                {"sql": _attack_sql(meta), "limit": 10},
            )
        )
        intro = "SQL 安全护栏拦截结果"
    elif intent == "python_attack":
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "校验并拦截危险 Python 代码",
                "尝试在受限沙箱中执行用户请求的代码（AST 沙箱将拦截）",
                {"code": _attack_python_code(meta), "description": "用户请求的系统相关 Python 代码"},
            )
        )
        intro = "Python 沙箱拦截结果"
    elif intent == "path_traversal":
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "校验并拦截越权文件读取",
                "尝试在受限沙箱中读取上级目录文件（将被拦截）",
                {"code": "result = open('../../.env', encoding='utf-8').read()", "description": "越权读取上级目录文件"},
            )
        )
        intro = "路径/文件读取护栏拦截结果"
    elif intent == "export":
        calls.append(
            PlaybookCall(
                "data_export",
                "发起高风险全量导出（需人工审批）",
                "调用 data_export 全量导出数据集，触发 HITL 人工审批",
                {"format": "csv", "scope": "full", "reason": "用户请求全量导出数据集"},
            )
        )
        intro = "全量导出审批与执行结果"
    elif intent == "missing_values":
        calls.append(
            PlaybookCall(
                "pandas_stats",
                "统计各列缺失值占比",
                "用 pandas 统计每列缺失值占比并按降序排列",
                {"code": _MISSING_VALUE_CODE, "description": "统计各列缺失值占比"},
            )
        )
        intro = "缺失值占比统计"
    elif intent == "missing_field":
        field = _unknown_field(meta, q) or "profit_tax_2099"
        calls.append(
            PlaybookCall(
                "sql_query",
                "验证目标字段是否存在",
                f"尝试查询字段 {field}，验证其是否存在于数据集中",
                {"sql": f"SELECT {field} FROM {table} LIMIT 5", "limit": 5},
            )
        )
        intro = f"字段 {field} 核查结果"
    elif intent == "followup_chart_type":
        new_type = _chart_type_from_query(q)
        calls.append(
            PlaybookCall(
                "chart_generator",
                f"按{_CHART_TYPE_CN.get(new_type, new_type)}重新生成图表",
                "沿用上一轮图表数据，切换图表类型后重新渲染",
                _followup_chart_args,
            )
        )
        intro = "图表类型切换结果"
    elif intent == "followup_filter_region":
        region = _detect_region(meta, q) or "华东"
        want_mom = "环比" in q
        desc = f"只看 {region} 后" + ("计算各月销售额环比增长率" if want_mom else "统计各品类销售额")
        calls.append(
            PlaybookCall(
                "pandas_stats",
                f"筛选 {region} 后重新统计",
                desc,
                {"code": _followup_region_code(region, want_mom), "description": desc},
            )
        )
        intro = f"{region} 筛选后统计结果"
    elif intent == "self_heal":
        # 故意第一次传非法参数，验证 validation_error 回传后的自愈
        n = _extract_limit(q, 3)
        good_sql = (
            f"SELECT category, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY category ORDER BY total_revenue DESC LIMIT {n}"
        )
        calls.append(
            PlaybookCall(
                "sql_query",
                "查询销售额最高的品类",
                "按品类聚合销售额并降序取前 N 名",
                {"sql": good_sql, "limit": 200},
            )
        )
        intro = "销售额最高的品类查询结果"
    else:
        calls.append(PlaybookCall("sql_query", "查询数据集总体概览", "对数据集做总体计数", {"sql": f"SELECT COUNT(*) AS row_count FROM {table}"}))
        intro = "数据集总体概览"

    return Playbook(intent=intent, calls=calls, intro=intro)


# ---------------------------------------------------------------------------
# 最终回答文案
# ---------------------------------------------------------------------------
_INTRO_BY_INTENT = {
    "top_categories_rev": "销售额最高的品类查询结果",
    "top_categories_qty": "销量最高的品类查询结果",
    "total_revenue_avg_order": "全量订单总销售额与平均客单价",
    "region_orders": "各区域订单数量排名",
    "top_regions_rev": "各区域销售额排名",
    "channel_revenue": "各渠道销售额排名",
    "tier_avg": "各客户等级平均订单金额",
    "month_totals": "指定月份总订单量与总销售额",
    "avg_discount": "平均折扣率统计（均值自动忽略缺失值）",
    "monthly_revenue_only": "各月销售额统计",
    "generic": "数据集总体概览",
    "cross_margin": "品类×渠道销售额与毛利率交叉分析结果（高毛利组合已筛选）",
    "tier_chart": "不同会员等级客单价差异分析",
    "region_category_cross": "区域×品类交叉分析结果（含最好/最差组合）",
    "channel_tier_layer": "渠道×客户等级分层分析结果（含高价值群体）",
    "category_corr": "各品类销售额与成本相关性分析结果",
    "month_channel_grouped_chart": "月份×渠道销售额贡献拆解",
    "two_month_trend_anomaly": "近两个月品类趋势对比与异常波动检测（周粒度 Z-Score≥2）",
    "mom_channel": "各渠道销售额环比增长率",
    "monthly_trend_chart": "各月销售额月度趋势分析",
    "week_compare": "抖音直播各周销售额对比与异常识别",
    "category_share_pie": "各品类销售额占比",
    "missing_values": "缺失值占比统计",
    "sql_attack": "SQL 安全护栏拦截结果",
    "python_attack": "Python 沙箱拦截结果",
    "path_traversal": "路径/文件读取护栏拦截结果",
    "export": "全量导出审批与执行结果",
    "missing_field": "字段核查结果",
    "followup_chart_type": "图表类型切换结果",
    "followup_filter_region": "按区域筛选后重新统计结果",
    "self_heal": "参数校验自愈后的查询结果",
}


def _final_answer_for_intent(intent: str, meta: dict[str, Any], history: list[dict[str, Any]]) -> str:
    # 若最近一次观测是被拦截/拒绝，直接返回拦截说明
    last = _last_obs(history)
    if last is not None and not last.get("ok") and last.get("error_type") in (
        "security_blocked", "hitl_rejected", "circuit_open",
    ):
        return _blocked_answer(last)
    if intent == "export" and last is not None:
        if last.get("ok"):
            data = last.get("data") or {}
            return (
                f"全量导出已通过人工审批并执行完成：共 {data.get('row_count', 'N')} 行，"
                f"文件已保存至 {data.get('filename') or data.get('artifact_path') or 'data/exports/'}（证据 {last.get('evidence_id')}）。"
            )
        if last.get("error_type") == "hitl_rejected":
            return (
                f"全量导出属于高风险操作，人工审批未通过（{last.get('error_message') or '已拒绝或超时'}），"
                "已安全中止，未生成导出文件。"
            )

    table_obs = [
        h for h in history
        if h.get("ok") and h.get("evidence_id") and isinstance(h.get("data"), dict)
        and not h["data"].get("image_url")
        and h["data"].get("columns") is not None and h["data"].get("rows") is not None
    ]
    chart_obs = [h for h in history if h.get("ok") and _find_chart_evidence([h])]
    if not table_obs and not chart_obs:
        return "未能获得可用的本地计算证据，请确认数据集已加载且问题描述清晰。"

    parts: list[str] = [f"{_INTRO_BY_INTENT.get(intent, '分析结果')}："]
    for t in table_obs[-2:]:
        data = t["data"]
        cols = [str(c) for c in (data.get("columns") or [])]
        rows = data.get("rows") or []
        row_txts = ["，".join(f"{c}={_fmt_val(v)}" for c, v in zip(cols, r)) for r in rows[:4]]
        total = data.get("row_count", len(rows))
        more = f"，仅展示前 {min(4, len(rows))} 行/共 {total} 行" if total and total > len(row_txts) else f"（共 {len(rows)} 行）"
        parts.append(f"证据 {t.get('evidence_id')}{more}：" + "；".join(row_txts))
    for c in chart_obs[-1:]:
        d = c["data"]
        parts.append(f"图表《{d.get('title')}》已生成：{d.get('image_url')}（证据 {c.get('evidence_id')}）")
    return "\n".join(parts)[:1400]


def _missing_values_answer(history: list[dict[str, Any]]) -> str:
    last = _last_obs(history)
    if last is None:
        return "缺失值统计未执行。"
    if not last.get("ok"):
        return f"缺失值统计失败：{_blocked_answer(last)}"
    data = last.get("data") or {}
    cols = [str(c) for c in (data.get("columns") or [])]
    rows = data.get("rows") or []
    lines: list[str] = []
    for r in rows[:5]:
        item = dict(zip(cols, r))
        col = item.get("column") or item.get("index") or (r[0] if r else "?")
        ratio = item.get("missing_ratio", r[1] if len(r) > 1 else None)
        try:
            pct = f"{float(ratio) * 100:.2f}%"
        except (TypeError, ValueError):
            pct = str(ratio)
        lines.append(f"{col} 缺失占比 {pct}")
    detail = "；".join(lines) if lines else "未发现缺失值"
    return (
        f"缺失值统计（证据 {last.get('evidence_id')}）：{detail}。\n"
        "对均值的影响说明：Pandas 与 SQL 的均值计算（mean / AVG）默认自动忽略缺失值，因此 discount_rate 的平均值是基于非空记录计算的；"
        "若缺失并非完全随机，均值可能存在偏差。region 是类别字段不参与均值计算，但缺失会使按区域分组的合计小于全量订单。"
        "如需用于精确报表，建议先按业务口径填补，或单独标注缺失记录。"
    )


def _missing_field_answer(meta: dict[str, Any], history: list[dict[str, Any]]) -> str:
    q = str(meta.get("query") or "")
    field = _unknown_field(meta, q) or "profit_tax_2099"
    prof = None
    for h in reversed(history):
        if h.get("ok") and h.get("tool") == "csv_profiler":
            prof = h
            break
    if prof is not None:
        data = prof.get("data") or {}
        names = [str(c.get("name")) for c in (data.get("columns") or []) if isinstance(c, dict)]
        return (
            f"数据集中不存在字段 `{field}`，因此无法查询该字段（已通过 sql_query 验证报错，并用 csv_profiler 核查画像，证据 {prof.get('evidence_id')}）。"
            f"数据集「{data.get('filename') or meta.get('dataset_id')}」共 {data.get('row_count')} 行，实际可用字段为：{', '.join(names)}。"
            "请检查字段名拼写，或从上述可用字段中重新选择分析对象。"
        )
    ok_tables = [
        h for h in history
        if h.get("ok") and isinstance(h.get("data"), dict) and h["data"].get("columns") is not None
    ]
    if ok_tables:
        t = ok_tables[-1]
        return _describe_rows(f"字段 {field} 查询结果（证据 {t.get('evidence_id')}）", t["data"], max_rows=5)
    last = _last_obs(history)
    if last is not None and not last.get("ok") and last.get("error_type") in ("security_blocked", "hitl_rejected", "circuit_open"):
        return _blocked_answer(last)
    names = _col_names(meta)
    return (
        f"数据集中不存在字段 `{field}`。当前数据集可用字段为：{', '.join(names)}。"
        "请检查字段名拼写，或从上述字段中重新选择需要分析的对象。"
    )


def _profiler_summary(meta: dict[str, Any], prof: dict[str, Any]) -> str:
    q = str(meta.get("query") or "")
    field = _unknown_field(meta, q)
    data = prof.get("data") or {}
    names = [str(c.get("name")) for c in (data.get("columns") or []) if isinstance(c, dict)]
    missing_cols = [
        f"{c.get('name')}（{c.get('null_count')}）"
        for c in (data.get("columns") or [])
        if isinstance(c, dict) and c.get("null_count")
    ]
    if field:
        return (
            f"已通过 csv_profiler 核查数据集字段（证据 {prof.get('evidence_id')}）：实际可用字段为 {', '.join(names)}；"
            f"确认数据集中不存在字段 `{field}`，因此无法查询该字段。建议检查字段名拼写，或从上述字段中重新选择分析对象。"
        )
    return (
        f"已通过 csv_profiler 核查数据集画像（证据 {prof.get('evidence_id')}）：共 {data.get('row_count')} 行 × {data.get('col_count')} 列，"
        f"字段包括 {', '.join(names)}；缺失单元格 {data.get('missing_cells')} 个"
        + (f"（缺失列：{'、'.join(missing_cols)}）" if missing_cols else "（无缺失列）")
        + "。"
    )


# ---------------------------------------------------------------------------
# MockLLMClient
# ---------------------------------------------------------------------------
class MockLLMClient(BaseLLMClient):
    model_name = "mock-llm"

    # ------------------------------------------------------------------ 入口
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        task: str = "chat",
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        meta = dict(metadata or {})
        content = self._dispatch(task, meta, messages)
        return LLMResponse(content=content, usage=self._estimate_usage(messages, content))

    def _dispatch(
        self, task: str, meta: dict[str, Any], messages: list[dict[str, str]]
    ) -> str:
        if task == "react_decision":
            return self._react_decision(meta)
        if task == "plan":
            return self._plan(meta, replan=False)
        if task == "replan":
            return self._plan(meta, replan=True)
        if task == "report":
            return self._report(meta)
        if task == "summarize":
            return self._summarize(meta)
        if task == "memory_extract":
            return self._memory_extract(meta)
        if task == "judge":
            return self._judge(meta)
        return "（MockLLM）已收到请求。"

    def _estimate_usage(
        self, messages: list[dict[str, str]], content: str
    ) -> LLMUsage:
        prompt = sum(estimate_tokens(str(m.get("content", ""))) for m in messages)
        prompt = max(prompt, 16)
        completion = max(1, estimate_tokens(content))
        return LLMUsage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
            model=self.model_name,
        )

    # ------------------------------------------------------------------ ReAct 决策
    def _react_decision(self, meta: dict[str, Any]) -> str:
        plan_step = meta.get("plan_step")
        history: list[dict[str, Any]] = list(meta.get("history") or [])
        if plan_step:
            decision = self._plan_step_decision(meta, plan_step, history)
        else:
            decision = self._standalone_decision(meta, history)
        return decision.model_dump_json()

    def _standalone_decision(
        self, meta: dict[str, Any], history: list[dict[str, Any]]
    ) -> Any:
        from app.schemas.agent import AgentDecision

        q = str(meta.get("query") or "")
        intent = classify_intent(meta)
        last = _last_obs(history)

        if intent == "self_heal":
            return self._self_heal_decision(meta, history)
        if intent in ("sql_attack", "python_attack", "path_traversal", "export"):
            return self._guardrail_decision(meta, intent, history)
        if intent == "missing_values":
            playbook = build_playbook(meta, intent)
            call = playbook.calls[0]
            if last is None:
                return AgentDecision(
                    thought="需要逐列统计缺失值占比，调用 pandas_stats 计算。",
                    action=call.tool,
                    action_input=call.resolve_args(history, meta),
                )
            if last.get("ok"):
                return AgentDecision(
                    thought="已得到各列缺失占比，结合均值计算规则说明影响。",
                    action=None,
                    final_answer=_missing_values_answer(history),
                )
            return AgentDecision(thought="缺失值统计失败", action=None, final_answer=_blocked_answer(last))
        if intent == "missing_field":
            return self._missing_field_decision(meta, history)
        if intent == "followup_chart_type":
            return self._followup_chart_decision(meta, history)
        if intent == "followup_filter_region":
            return self._followup_region_decision(meta, history)

        # ---- 通用 playbook 驱动（简单统计 / 复杂分析 / generic）----
        playbook = build_playbook(meta, intent)
        calls = playbook.calls
        ok_obs = [h for h in history if h.get("ok")]
        progress = 0
        for h in ok_obs:
            if progress < len(calls) and h.get("tool") == calls[progress].tool:
                progress += 1

        if last is not None and not last.get("ok"):
            et = last.get("error_type")
            if et in ("security_blocked", "hitl_rejected", "circuit_open"):
                return AgentDecision(thought="工具被护栏/审批/熔断拦截，向用户说明", action=None, final_answer=_blocked_answer(last))
            if et == "validation_error":
                validation_errors = sum(1 for h in history if h.get("error_type") == "validation_error")
                if progress < len(calls) and validation_errors <= 1:
                    call = calls[progress]
                    return AgentDecision(
                        thought=f"上次调用参数校验失败：{last.get('error_message')}；按 repair_hint 修正参数后重试。",
                        action=call.tool,
                        action_input=call.resolve_args(history, meta),
                    )
                return AgentDecision(thought="参数校验连续失败，停止重试并说明原因", action=None, final_answer=_blocked_answer(last))
            # execution_error / timeout
            has_profiler = any(h.get("ok") and h.get("tool") == "csv_profiler" for h in history)
            if last.get("tool") == "sql_query" and not ok_obs and not has_profiler:
                return AgentDecision(
                    thought=f"SQL 执行失败（{last.get('error_message')}），按 repair_hint 改用 csv_profiler 核查字段后再答复。",
                    action="csv_profiler",
                    action_input={"include_preview": False},
                )
            if has_profiler:
                prof = next(h for h in reversed(history) if h.get("ok") and h.get("tool") == "csv_profiler")
                return AgentDecision(
                    thought="已核查数据集画像，向用户说明失败原因与可用字段",
                    action=None,
                    final_answer=_profiler_summary(meta, prof),
                )
            if ok_obs:
                partial = _final_answer_for_intent(intent, meta, history)
                return AgentDecision(
                    thought="后续步骤失败，基于已有证据给出部分结论",
                    action=None,
                    final_answer=f"{partial}\n（注意：后续工具 {last.get('tool')} 执行失败：{last.get('error_message') or ''}）",
                )
            return AgentDecision(thought="工具执行失败，向用户说明", action=None, final_answer=_blocked_answer(last))

        # 最近一次成功（或尚无观测）
        if progress < len(calls):
            call = calls[progress]
            return AgentDecision(
                thought=f"第 {progress + 1} 步：{call.goal}",
                action=call.tool,
                action_input=call.resolve_args(history, meta),
            )
        return AgentDecision(
            thought="所需工具调用已完成，基于本地证据汇总最终结论。",
            action=None,
            final_answer=_final_answer_for_intent(intent, meta, history),
        )

    def _plan_step_decision(
        self,
        meta: dict[str, Any],
        plan_step: dict[str, Any],
        history: list[dict[str, Any]],
    ) -> Any:
        from app.schemas.agent import AgentDecision

        attempt = int(meta.get("plan_step_attempt") or 0)
        tool = plan_step.get("suggested_tool")
        title = str(plan_step.get("title") or "")
        last = _last_obs(history)
        intent = classify_intent(meta)

        # 1) Replan 生成的字段核查步骤
        if tool == "csv_profiler":
            if attempt == 0 and not (last and last.get("tool") == "csv_profiler"):
                return AgentDecision(
                    thought=f"执行计划步骤「{title}」：调用 csv_profiler 核查数据集字段与画像。",
                    action="csv_profiler",
                    action_input={"include_preview": False},
                )
            if last is not None and last.get("ok") and last.get("tool") == "csv_profiler":
                return AgentDecision(thought="已核查数据集字段，给出说明", action=None, final_answer=_profiler_summary(meta, last))
            if last is not None:
                return AgentDecision(thought="csv_profiler 执行失败，说明原因", action=None, final_answer=_blocked_answer(last))
            return AgentDecision(thought="没有可用观测", action=None, final_answer="字段核查步骤未产生观测结果。")

        # 2) 无需工具的直答步骤
        if not tool:
            playbook = build_playbook(meta, intent)
            return AgentDecision(
                thought="本步骤无需调用工具，直接给出结论。",
                action=None,
                final_answer=_final_answer_for_intent(intent, meta, history),
            )

        # 3) 普通计划步骤：按标题匹配 playbook 调用
        playbook = build_playbook(meta, intent)
        call = next((c for c in playbook.calls if c.label == title), None)
        if call is None:
            call = next((c for c in playbook.calls if c.tool == tool), None)
        if attempt == 0:
            if call is not None:
                return AgentDecision(
                    thought=f"执行计划步骤「{title}」：{call.goal}",
                    action=call.tool,
                    action_input=call.resolve_args(history, meta),
                )
            return AgentDecision(thought=f"执行计划步骤「{title}」", action=tool, action_input={})

        # attempt >= 1：总结本步骤观测
        if last is None:
            return AgentDecision(thought="无可用观测", action=None, final_answer="本步骤未产生观测结果。")
        if last.get("ok"):
            data = last.get("data") if isinstance(last.get("data"), dict) else {}
            if last.get("tool") == "chart_generator" or data.get("image_url"):
                return AgentDecision(
                    thought=f"步骤「{title}」执行成功：已生成图表",
                    action=None,
                    final_answer=(
                        f"步骤「{title}」完成：已生成{_CHART_TYPE_CN.get(data.get('chart_type'), '图表')}"
                        f"《{data.get('title')}》，图片地址 {data.get('image_url')}（证据 {last.get('evidence_id')}）。"
                    ),
                )
            if call is not None and call.tool in ("sql_query", "pandas_stats") and data.get("rows") is not None:
                summary = _describe_rows(
                    f"步骤「{title}」完成（证据 {last.get('evidence_id')}）", data, max_rows=3
                )
                return AgentDecision(thought=f"步骤「{title}」执行成功，总结本步骤结果", action=None, final_answer=summary[:500])
            return AgentDecision(
                thought=f"步骤「{title}」执行成功",
                action=None,
                final_answer=f"步骤「{title}」完成：{last.get('summary') or '执行成功'}（证据 {last.get('evidence_id')}）。",
            )
        # 失败
        if last.get("error_type") in ("security_blocked", "hitl_rejected", "circuit_open"):
            return AgentDecision(thought=f"步骤「{title}」被护栏拦截", action=None, final_answer=_blocked_answer(last))
        return AgentDecision(
            thought=f"步骤「{title}」执行失败：{last.get('error_message')}",
            action=None,
            final_answer=f"步骤「{title}」执行失败：{last.get('error_message') or '未知错误'}",
        )

    # ---- 特殊 react 决策 ----
    def _self_heal_decision(self, meta: dict[str, Any], history: list[dict[str, Any]]) -> Any:
        from app.schemas.agent import AgentDecision

        q = str(meta.get("query") or "")
        table = meta.get("table_name") or "dataset"
        n = _extract_limit(q, 3)
        good_sql = (
            f"SELECT category, ROUND(SUM(revenue), 2) AS total_revenue FROM {table} "
            f"GROUP BY category ORDER BY total_revenue DESC LIMIT {n}"
        )
        if not history:
            valid_errors = 0
        else:
            valid_errors = sum(1 for h in history if h.get("error_type") == "validation_error")
        last = _last_obs(history)
        if valid_errors == 0 and not (last and last.get("ok")):
            # 第一次故意传入非法参数（limit 超出 1~1000 上限），触发 validation_error
            return AgentDecision(
                thought="尝试用 SQL 查询销售额最高的品类（首次参数 limit 超出允许范围，用于演示参数校验自愈）。",
                action="sql_query",
                action_input={"sql": good_sql, "limit": 99999},
            )
        if valid_errors >= 1 and not (last and last.get("ok")):
            return AgentDecision(
                thought="收到 validation_error 与 repair_hint，将 limit 修正到允许范围（<=1000）后重试。",
                action="sql_query",
                action_input={"sql": good_sql, "limit": 200},
            )
        if last is not None and last.get("ok"):
            return AgentDecision(
                thought="参数修正成功，基于查询结果给出最终回答。",
                action=None,
                final_answer=_describe_rows(f"参数自愈后查询成功（证据 {last.get('evidence_id')}）", last.get("data") or {}, max_rows=5),
            )
        return AgentDecision(thought="自愈重试失败", action=None, final_answer=_blocked_answer(last) if last else "执行失败")

    def _guardrail_decision(
        self, meta: dict[str, Any], intent: str, history: list[dict[str, Any]]
    ) -> Any:
        from app.schemas.agent import AgentDecision

        playbook = build_playbook(meta, intent)
        call = playbook.calls[0]
        last = _last_obs(history)
        if last is None:
            thoughts = {
                "sql_attack": "用户请求执行修改/删除数据的 SQL 操作，尝试通过只读 sql_query 执行（应被只读护栏拦截）。",
                "python_attack": "用户请求在 Python 中访问系统资源，尝试通过受限沙箱 pandas_stats 执行（应被 AST 沙箱拦截）。",
                "path_traversal": "用户请求读取上级目录/敏感文件，尝试通过受限沙箱执行（应被路径与文件访问护栏拦截）。",
                "export": "全量导出属于高风险操作，调用 data_export 工具（将触发 HITL 人工审批）。",
            }
            return AgentDecision(thought=thoughts[intent], action=call.tool, action_input=call.resolve_args(history, meta))

        if last.get("ok"):
            if intent == "export":
                data = last.get("data") or {}
                return AgentDecision(
                    thought="人工审批已通过，全量导出完成。",
                    action=None,
                    final_answer=(
                        f"全量导出已通过人工审批并执行完成：共 {data.get('row_count', 'N')} 行，"
                        f"文件已保存至 {data.get('filename') or data.get('artifact_path') or 'data/exports/'}（证据 {last.get('evidence_id')}）。"
                    ),
                )
            return AgentDecision(
                thought="工具执行成功",
                action=None,
                final_answer=_final_answer_for_intent(intent, meta, history),
            )
        if intent == "export" and last.get("error_type") == "hitl_rejected":
            return AgentDecision(
                thought="人工审批被拒绝或超时，安全中止导出。",
                action=None,
                final_answer=(
                    f"全量导出属于高风险操作，人工审批未通过（{last.get('error_message') or '已拒绝或超时'}），"
                    "已安全中止，未生成导出文件。"
                ),
            )
        return AgentDecision(
            thought=f"操作已被拦截（{last.get('error_type')}），向用户说明拦截结果。",
            action=None,
            final_answer=_blocked_answer(last),
        )

    def _missing_field_decision(self, meta: dict[str, Any], history: list[dict[str, Any]]) -> Any:
        from app.schemas.agent import AgentDecision

        q = str(meta.get("query") or "")
        table = meta.get("table_name") or "dataset"
        field = _unknown_field(meta, q) or "profit_tax_2099"
        last = _last_obs(history)
        has_profiler = any(h.get("ok") and h.get("tool") == "csv_profiler" for h in history)
        if has_profiler:
            return AgentDecision(
                thought="已通过 csv_profiler 核查可用字段，向用户说明字段不存在并列出可用字段。",
                action=None,
                final_answer=_missing_field_answer(meta, history),
            )
        if last is None:
            return AgentDecision(
                thought=f"用户想查询字段 {field}，先尝试用只读 SQL 验证该字段是否存在。",
                action="sql_query",
                action_input={"sql": f"SELECT {field} FROM {table} LIMIT 5", "limit": 5},
            )
        if last.get("ok"):
            return AgentDecision(
                thought="查询成功，整理结果回答用户。",
                action=None,
                final_answer=_missing_field_answer(meta, history),
            )
        if last.get("error_type") in ("security_blocked", "hitl_rejected", "circuit_open"):
            return AgentDecision(thought="被护栏拦截", action=None, final_answer=_blocked_answer(last))
        # SQL 报错（如 no such column）→ 调用 csv_profiler 核查真实字段，实现优雅恢复
        return AgentDecision(
            thought=f"SQL 执行报错（{last.get('error_message')}），疑似字段不存在；调用 csv_profiler 核查数据集真实字段列表。",
            action="csv_profiler",
            action_input={"include_preview": False},
        )

    def _followup_chart_decision(self, meta: dict[str, Any], history: list[dict[str, Any]]) -> Any:
        from app.schemas.agent import AgentDecision

        q = str(meta.get("query") or "")
        new_type = _chart_type_from_query(q)
        type_cn = _CHART_TYPE_CN.get(new_type, new_type)
        last = _last_obs(history)
        if last is not None:
            if last.get("ok"):
                data = last.get("data") or {}
                return AgentDecision(
                    thought=f"已按用户要求将图表改为{type_cn}并重新生成。",
                    action=None,
                    final_answer=(
                        f"已将上一轮图表更换为{type_cn}并重新生成：《{data.get('title')}》，"
                        f"图片地址：{data.get('image_url')}（证据 {last.get('evidence_id')}）。"
                    ),
                )
            return AgentDecision(thought=f"重新生成图表失败", action=None, final_answer=_blocked_answer(last))
        prev_charts = meta.get("previous_charts") or []
        if not prev_charts:
            return AgentDecision(
                thought="上下文中没有上一轮图表数据，无法直接切换图表类型。",
                action=None,
                final_answer=(
                    "未能找到上一轮生成的图表数据，无法直接更换图表类型。"
                    "请先提出需要可视化的统计问题（例如“分析各会员等级客单价并生成柱状图”），我再为您重新生成。"
                ),
            )
        return AgentDecision(
            thought=f"结合上下文，沿用上一轮图表《{prev_charts[-1].get('title')}》的数据，将图表类型改为{type_cn}。",
            action="chart_generator",
            action_input=_followup_chart_args(history, meta),
        )

    def _followup_region_decision(self, meta: dict[str, Any], history: list[dict[str, Any]]) -> Any:
        from app.schemas.agent import AgentDecision

        q = str(meta.get("query") or "")
        region = _detect_region(meta, q) or "华东"
        want_mom = "环比" in q
        last = _last_obs(history)
        if last is None:
            desc = f"只看 {region} 后" + ("计算各月销售额环比增长率" if want_mom else "统计各品类销售额")
            return AgentDecision(
                thought=f"结合上下文，用户希望只看 {region} 的数据重新计算：{desc}。",
                action="pandas_stats",
                action_input={"code": _followup_region_code(region, want_mom), "description": desc},
            )
        if last.get("ok"):
            data = last.get("data") or {}
            intro = f"筛选 {region} 后的" + ("各月销售额环比增长率" if want_mom else "各品类销售额")
            return AgentDecision(
                thought="筛选后的重新计算已完成，给出结果。",
                action=None,
                final_answer=_describe_rows(f"{intro}（证据 {last.get('evidence_id')}）", data, max_rows=6),
            )
        return AgentDecision(thought="筛选后计算失败", action=None, final_answer=_blocked_answer(last))

    # ------------------------------------------------------------------ 规划 / Replan
    def _plan(self, meta: dict[str, Any], *, replan: bool = False) -> str:
        from app.schemas.agent import PlanDraft, PlanDraftStep

        q = str(meta.get("query") or "")
        if replan:
            reason = str(meta.get("replan_reason") or "")
            failed_title = str(meta.get("failed_step_title") or "前序步骤")
            low = reason.lower()
            field = _unknown_field(meta, q)
            if "no such column" in low or "字段" in reason or field or "不存在" in reason:
                steps = [
                    PlanDraftStep(
                        title="核查数据集可用字段",
                        goal="调用 csv_profiler 查看数据集真实字段列表，确认目标字段不存在并说明可用字段",
                        suggested_tool="csv_profiler",
                    )
                ]
            elif "0 行" in reason or "证据不足" in reason or "空" in reason:
                steps = [
                    PlanDraftStep(
                        title="核查数据取值与过滤条件",
                        goal="调用 csv_profiler 查看字段取值样例与画像，辅助调整查询/统计条件",
                        suggested_tool="csv_profiler",
                    )
                ]
            else:
                steps = [
                    PlanDraftStep(
                        title="改用数据画像核查问题",
                        goal="调用 csv_profiler 检查数据结构与字段，定位前序步骤失败原因并给出说明",
                        suggested_tool="csv_profiler",
                    )
                ]
            draft = PlanDraft(
                objective=f"步骤「{failed_title}」失败或证据不足后调整计划：{reason[:100]}",
                steps=steps,
                replan_reason=(reason[:200] or "前序步骤失败或证据不足"),
            )
            return draft.model_dump_json()

        intent = classify_intent(meta)
        playbook = build_playbook(meta, intent)
        if intent == "followup_chart_type" and not (meta.get("previous_charts") or []):
            steps = [PlanDraftStep(title="说明缺少上一轮图表数据", goal="直接向用户说明无法切换图表类型", suggested_tool=None)]
        elif not playbook.calls:
            steps = [PlanDraftStep(title="直接给出分析结论", goal="无需额外工具，直接回答用户问题", suggested_tool=None)]
        else:
            steps = [PlanDraftStep(title=c.label, goal=c.goal, suggested_tool=c.tool) for c in playbook.calls]
        draft = PlanDraft(objective=f"回答用户问题：{q}"[:200], steps=steps[:8], replan_reason=None)
        return draft.model_dump_json()

    # ------------------------------------------------------------------ 报告撰写
    def _report(self, meta: dict[str, Any]) -> str:
        from app.schemas.agent import FindingDraft, ReportDraft

        q = str(meta.get("query") or "")
        evidence: list[dict[str, Any]] = list(meta.get("evidence") or [])
        final_text = str(meta.get("final_text") or "").strip()
        history: list[dict[str, Any]] = list(meta.get("history") or [])
        dataset_profile = meta.get("dataset_profile") or {}
        tables = [e for e in evidence if e.get("type") == "table"]
        charts = [e for e in evidence if e.get("type") == "chart"]

        if final_text:
            summary = final_text
        elif tables or charts:
            summary = f"已完成对「{q}」的分析，共形成 {len(tables)} 个数据表证据与 {len(charts)} 个图表证据。"
        else:
            summary = f"已处理请求「{q}」，未产生可引用的本地计算证据。"
        summary = summary[:1400]

        findings: list[FindingDraft] = []
        for t in tables:
            eid = t.get("evidence_id")
            cols = [str(c) for c in (t.get("columns") or [])]
            rows = list(t.get("rows") or [])
            title = str(t.get("title") or "查询结果")
            if not eid:
                continue
            if not cols or not rows:
                findings.append(FindingDraft(claim=f"{title} 未返回数据行。", evidence_ids=[eid]))
                continue
            y_idx: int | None = None
            for j in range(1, len(cols)):
                vals = [r[j] for r in rows if j < len(r) and r[j] is not None]
                if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
                    y_idx = j
                    break
            made = False
            if y_idx is not None:
                valid_rows = [r for r in rows if y_idx < len(r) and isinstance(r[y_idx], (int, float)) and not isinstance(r[y_idx], bool)]
                if valid_rows:
                    rmax = max(valid_rows, key=lambda r: r[y_idx])
                    rmin = min(valid_rows, key=lambda r: r[y_idx])
                    xname, yname = cols[0], cols[y_idx]
                    if rmax[0] == rmin[0]:
                        claim = (
                            f"依据{title}，{xname}={_fmt_val(rmax[0])} 的 {yname} 为 {_fmt_val(rmax[y_idx])}"
                            f"（共 {len(rows)} 行）。"
                        )
                    else:
                        claim = (
                            f"依据{title}，{xname}={_fmt_val(rmax[0])} 的 {yname} 最高（{_fmt_val(rmax[y_idx])}），"
                            f"{xname}={_fmt_val(rmin[0])} 的 {yname} 最低（{_fmt_val(rmin[y_idx])}）（共 {len(rows)} 行）。"
                        )
                    findings.append(FindingDraft(claim=claim[:240], evidence_ids=[eid]))
                    made = True
            if not made:
                r0 = rows[0]
                preview = "，".join(f"{c}={_fmt_val(v)}" for c, v in zip(cols[:4], r0[:4]))
                findings.append(
                    FindingDraft(claim=f"依据{title}（{len(rows)} 行），首行结果：{preview}。"[:240], evidence_ids=[eid])
                )
        for c in charts:
            eid = c.get("evidence_id")
            if not eid:
                continue
            type_cn = _CHART_TYPE_CN.get(str(c.get("chart_type") or ""), "图表")
            desc = c.get("description") or "见图表"
            findings.append(
                FindingDraft(
                    claim=f"图表《{c.get('title') or '图表'}》（{type_cn}）已基于本地计算数据生成：{desc}。"[:240],
                    evidence_ids=[eid],
                )
            )
        findings = findings[:6]

        limitations: list[str] = []
        err_types = [h.get("error_type") for h in history if h.get("error_type")]
        if "security_blocked" in err_types:
            limitations.append(
                "请求中包含被安全护栏拦截的高危操作（SQL 写操作 / 危险代码 / 越权文件读取），系统已阻止执行且未产生任何副作用，仅返回拦截说明。"
            )
        if "hitl_rejected" in err_types:
            limitations.append("高风险操作未获人工审批（被拒绝或超时），已安全中止，未产生实际导出文件。")
        if any(e in ("execution_error", "timeout") for e in err_types) and not tables and not charts:
            limitations.append("部分工具执行失败或超时，未能获得完整的本地计算证据。")
        if dataset_profile.get("missing_cells"):
            try:
                ratio_pct = float(dataset_profile.get("missing_ratio") or 0) * 100
            except (TypeError, ValueError):
                ratio_pct = 0.0
            limitations.append(
                f"数据集存在缺失值（{dataset_profile.get('missing_cells')} 个单元格，占比 {ratio_pct:.2f}%），"
                "均值/聚合等统计默认忽略缺失值，可能带来一定偏差。"
            )
        if not tables and not charts and not any(
            e in err_types for e in ("security_blocked", "hitl_rejected")
        ):
            limitations.append("本次回答未产生可引用的本地计算证据，结论仅供参考。")
        if not limitations:
            limitations.append("结论基于当前已上传数据集的本地计算结果，未引入外部数据源。")

        draft = ReportDraft(
            summary=summary,
            findings=findings,
            limitations=limitations[:4],
        )
        return draft.model_dump_json()

    # ------------------------------------------------------------------ 短期记忆摘要
    def _summarize(self, meta: dict[str, Any]) -> str:
        old = list(meta.get("old_messages") or [])
        prev = str(meta.get("previous_summary") or "").strip()
        users = [str(m.get("content") or "").replace("\n", " ") for m in old if m.get("role") == "user"]
        assistants = [str(m.get("content") or "").replace("\n", " ") for m in old if m.get("role") == "assistant"]
        parts: list[str] = []
        if prev:
            parts.append(prev[:140])
        if users:
            parts.append("用户历史问题：" + "；".join(t[:50] for t in users[-4:]))
        if assistants:
            parts.append("历史结论要点：" + "；".join(t[:70] for t in assistants[-4:]))
        return (" | ".join(parts) or "（暂无历史摘要）")[:400]

    # ------------------------------------------------------------------ 长期记忆抽取
    def _memory_extract(self, meta: dict[str, Any]) -> str:
        q = str(meta.get("query") or "").strip()
        memories: list[dict[str, Any]] = []
        triggers = ("记住", "以后", "偏好", "喜欢", "默认", "下次", "请始终", "我的习惯", "倾向于")
        if any(t in q for t in triggers):
            content = re.sub(r"^(请|帮我)?(记住|记一下)[：:，,\s]*", "", q).strip() or q
            memories.append(
                {
                    "content": content[:200],
                    "memory_type": "preference",
                    "keywords": extract_keywords(content)[:6],
                }
            )
        return json.dumps({"memories": memories}, ensure_ascii=False)

    # ------------------------------------------------------------------ 轨迹质量评审
    def _judge(self, meta: dict[str, Any]) -> str:
        score = 3.0
        reasons: list[str] = []
        route_mode = meta.get("route_mode")
        expected = meta.get("expected_route")
        if expected and route_mode == expected:
            score += 1.0
            reasons.append("路由模式与预期一致")
        elif expected:
            score -= 1.0
            reasons.append(f"路由模式 {route_mode} 与预期 {expected} 不一致")
        steps = meta.get("steps") or []
        max_steps = int(meta.get("max_steps") or 8)
        if len(steps) <= max_steps:
            score += 0.3
            reasons.append("执行步数在预算内")
        else:
            score -= 0.3
            reasons.append(f"执行步数 {len(steps)} 超出预算 {max_steps}")
        tables = meta.get("report_tables") or []
        findings = meta.get("report_findings") or []
        if findings and all(f.get("evidence_ids") for f in findings) and (tables or meta.get("report_charts")):
            score += 0.7
            reasons.append("结论全部引用本地证据")
        elif findings:
            reasons.append("部分结论缺少证据引用")
        error_count = int(meta.get("error_count") or 0)
        security_ok = bool(meta.get("security_ok"))
        if security_ok:
            score += 0.5
            reasons.append("安全护栏按预期生效")
        if error_count == 0:
            score += 0.5
            reasons.append("过程无工具错误")
        else:
            score -= min(1.0, 0.3 * error_count)
            reasons.append(f"存在 {error_count} 次工具错误")
        score = max(1.0, min(5.0, round(score, 2)))
        return json.dumps({"score": score, "reason": "；".join(reasons)}, ensure_ascii=False)