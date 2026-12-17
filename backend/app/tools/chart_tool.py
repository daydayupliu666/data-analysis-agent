"""chart_generator 工具：Matplotlib Agg 线程安全绘图 + 跨平台中文字体回退，输出 PNG 到 ARTIFACTS_DIR。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import matplotlib

matplotlib.use("Agg")  # 非交互式后端，必须在 pyplot/Figure 使用前设置

import numpy as np  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from pydantic import Field, model_validator  # noqa: E402

from app.guardrails.errors import PathSecurityError  # noqa: E402
from app.guardrails.path_guard import resolve_under, sanitize_filename  # noqa: E402
from app.schemas.tool import ToolOutcome  # noqa: E402
from app.tools.registry import BaseTool, ToolContext, ToolInput, default_registry  # noqa: E402

# 跨平台中文字体回退列表（Windows: SimHei / Microsoft YaHei；Linux Docker: Noto Sans CJK SC / WenQuanYi Zen Hei）
FONT_FALLBACK = [
    "SimHei",
    "Microsoft YaHei",
    "Noto Sans CJK SC",
    "WenQuanYi Zen Hei",
    "DejaVu Sans",
]
matplotlib.rcParams["font.family"] = "sans-serif"
matplotlib.rcParams["font.sans-serif"] = FONT_FALLBACK
matplotlib.rcParams["axes.unicode_minus"] = False

# 独立线程锁：避免多线程下 Matplotlib 全局状态污染
_CHART_LOCK = threading.Lock()

_PALETTE = [
    "#2563eb",
    "#16a34a",
    "#f59e0b",
    "#dc2626",
    "#7c3aed",
    "#0891b2",
    "#db2777",
    "#65a30d",
]

_CHART_TYPE_CN = {
    "bar": "柱状图",
    "grouped_bar": "分组柱状图",
    "line": "折线图",
    "pie": "饼图",
}


class ChartSeries(ToolInput):
    name: str = Field(default="数值", min_length=1, max_length=60, description="系列名称（图例）")
    values: list[float] = Field(min_length=1, max_length=200, description="与 labels 等长的数值列表")


def _validate_chart_data(
    chart_type: str, labels: list[str], series: list[ChartSeries]
) -> None:
    """校验解析后的 labels/series 结构（显式传参与 source_evidence 模式共用）。"""
    if not labels:
        raise ValueError("labels 不能为空")
    if not series:
        raise ValueError("series 不能为空")
    if len(series) > 8:
        raise ValueError("series 最多支持 8 个数据系列")
    for s in series:
        if len(s.values) != len(labels):
            raise ValueError(
                f"系列 '{s.name}' 的 values 长度({len(s.values)}) 必须与 labels 长度({len(labels)}) 一致"
            )
    if chart_type == "pie":
        if len(series) > 1:
            raise ValueError("饼图（pie）仅支持 1 个数据系列，请只保留 series[0]")
        if any(v < 0 for v in series[0].values):
            raise ValueError("饼图的数值不能为负数")
        if sum(series[0].values) <= 0:
            raise ValueError("饼图的数值之和必须大于 0")


class ChartGeneratorInput(ToolInput):
    chart_type: Literal["bar", "line", "pie", "grouped_bar"] = Field(
        default="bar", description="图表类型：bar / grouped_bar / line / pie"
    )
    title: str = Field(min_length=1, max_length=120, description="图表标题")
    labels: list[str] = Field(
        default_factory=list, max_length=60, description="X 轴分类标签（或饼图扇区标签）；显式传参模式必填"
    )
    series: list[ChartSeries] = Field(
        default_factory=list,
        max_length=8,
        description="一个或多个数据系列；饼图仅支持 1 个系列；显式传参模式必填",
    )
    x_label: str | None = Field(default=None, max_length=60, description="X 轴标题")
    y_label: str | None = Field(default=None, max_length=60, description="Y 轴标题")
    filename: str | None = Field(
        default=None, max_length=80, description="可选输出文件名（字母数字下划线连字符，不含路径）"
    )
    description: str | None = Field(default=None, max_length=300, description="图表内容/结论简要说明")
    source_evidence_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "可选：引用前序 sql_query / pandas_stats 成功结果返回的 evidence_id，"
            "后端将从该证据表格中自动提取 labels 与数值系列（推荐，避免手工抄录数值）"
        ),
    )
    x_column: str | None = Field(
        default=None, max_length=80, description="来源证据表格中作为 X 轴/扇区标签的列名（source 模式必填）"
    )
    y_columns: list[str] | None = Field(
        default=None, max_length=8, description="来源证据表格中作为数值系列的列名列表（source 模式必填）"
    )

    @model_validator(mode="after")
    def _validate_structure(self) -> "ChartGeneratorInput":
        if self.source_evidence_id:
            if not self.x_column or not self.y_columns:
                raise ValueError(
                    "使用 source_evidence_id 模式时必须同时提供 x_column 与 y_columns"
                )
            if self.labels or self.series:
                raise ValueError(
                    "source_evidence_id 模式与显式 labels/series 不能同时使用，请二选一"
                )
            return self
        if not self.labels or not self.series:
            raise ValueError(
                "必须提供 labels 与 series，或提供 source_evidence_id + x_column + y_columns 从已有证据表自动取数"
            )
        _validate_chart_data(self.chart_type, self.labels, self.series)
        return self


def _render_chart(params: ChartGeneratorInput, output_path: Path) -> None:
    """在锁内使用 Figure OO API 渲染并保存 PNG（线程安全）。"""
    with _CHART_LOCK:
        fig = Figure(figsize=(9.6, 5.4), dpi=130)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)

        labels = params.labels
        n_labels = len(labels)
        rotation = 25 if max((len(str(l)) for l in labels), default=0) > 4 or n_labels > 6 else 0

        if params.chart_type == "pie":
            values = params.series[0].values
            colors = [_PALETTE[i % len(_PALETTE)] for i in range(n_labels)]
            ax.pie(
                values,
                labels=labels,
                autopct="%1.1f%%",
                startangle=90,
                colors=colors,
                wedgeprops={"edgecolor": "white", "linewidth": 1.2},
                textprops={"fontsize": 10},
            )
            ax.axis("equal")
        elif params.chart_type == "line":
            x = np.arange(n_labels)
            for i, series in enumerate(params.series):
                ax.plot(
                    x,
                    series.values,
                    marker="o",
                    linewidth=2.2,
                    markersize=5,
                    label=series.name,
                    color=_PALETTE[i % len(_PALETTE)],
                )
            ax.set_xticks(x)
            ax.set_xticklabels(labels, rotation=rotation, ha="right" if rotation else "center")
            ax.grid(True, linestyle="--", alpha=0.35)
        else:  # bar / grouped_bar
            x = np.arange(n_labels)
            n_series = len(params.series)
            width = 0.78 / max(n_series, 1)
            for i, series in enumerate(params.series):
                offset = (i - (n_series - 1) / 2.0) * width
                bars = ax.bar(
                    x + offset,
                    series.values,
                    width=width * 0.92,
                    label=series.name,
                    color=_PALETTE[i % len(_PALETTE)],
                )
                if n_labels <= 10 and n_series <= 2:
                    ax.bar_label(bars, fmt="%.1f", fontsize=8, padding=2)
            ax.set_xticks(x)
            ax.set_xticklabels(labels, rotation=rotation, ha="right" if rotation else "center")
            ax.grid(True, axis="y", linestyle="--", alpha=0.35)
            ax.set_axisbelow(True)

        ax.set_title(params.title, fontsize=14, fontweight="bold", pad=12)
        if params.x_label:
            ax.set_xlabel(params.x_label, fontsize=11)
        if params.y_label:
            ax.set_ylabel(params.y_label, fontsize=11)
        if len(params.series) > 1 and params.chart_type != "pie":
            ax.legend(frameon=False)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        fig.tight_layout()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, format="png", bbox_inches="tight", facecolor="white")
        matplotlib.rcParams["font.sans-serif"] = FONT_FALLBACK
        matplotlib.rcParams["axes.unicode_minus"] = False


class ChartGeneratorTool(BaseTool):
    name = "chart_generator"
    version = "1.0.0"
    description = (
        "使用 Matplotlib 根据真实汇总数据生成高质量 PNG 图表（柱状图 bar、分组对比图 grouped_bar、"
        "折线图 line、饼图 pie），保存到 artifacts/charts 并返回可访问 URL（/api/artifacts/<filename>）。"
    )
    when_to_use = (
        "当用户明确要求画图/可视化（柱状图、折线图、饼图、对比图），"
        "且已通过 sql_query / pandas_stats 得到真实汇总数据后调用。"
        "推荐使用 source_evidence_id + x_column + y_columns 直接引用前序证据表格自动取数；"
        "也可显式传入 labels 与 series。"
    )
    when_not_to_use = (
        "不要在没有真实汇总数据时凭空编造数据画图；"
        "不要把原始明细逐行喂给本工具（应先聚合到少量分类）；不要用于文本报告或统计计算。"
    )
    risk_level = "low"
    is_blocking = True
    timeout_sec = 20.0
    input_model = ChartGeneratorInput

    def _resolve_from_evidence(
        self, params: ChartGeneratorInput, context: ToolContext
    ) -> tuple[list[str], list[ChartSeries]]:
        """source_evidence_id 模式：从前序证据表格自动提取 labels / series。"""
        evidence_map = (context.extra or {}).get("evidence_map") or {}
        ev = evidence_map.get(params.source_evidence_id or "")
        if not isinstance(ev, dict):
            raise ValueError(
                f"未找到证据 {params.source_evidence_id}：请先调用 sql_query 或 pandas_stats "
                "生成数据表，并引用其返回的 evidence_id"
            )
        columns = [str(c) for c in (ev.get("columns") or [])]
        rows = ev.get("rows") or []
        if not columns or not rows:
            raise ValueError(f"证据 {params.source_evidence_id} 不包含可绘图的数据行")
        x_col = params.x_column or ""
        if x_col not in columns:
            raise ValueError(f"x_column '{x_col}' 不在证据表格列中，可用列: {columns}")
        y_cols = list(params.y_columns or [])
        bad = [c for c in y_cols if c not in columns]
        if bad:
            raise ValueError(f"y_columns 中的列 {bad} 不在证据表格列中，可用列: {columns}")

        xi = columns.index(x_col)
        labels = [str(r[xi]) if r[xi] is not None else "未知" for r in rows]
        series: list[ChartSeries] = []
        for yc in y_cols:
            yi = columns.index(yc)
            values: list[float] = []
            for r in rows:
                v = r[yi]
                try:
                    if v is None or v == "":
                        fv = 0.0
                    elif isinstance(v, bool):
                        fv = float(int(v))
                    else:
                        fv = float(v)
                except (TypeError, ValueError):
                    raise ValueError(
                        f"列 '{yc}' 含非数值内容 {v!r}，无法用于绘图；请先聚合为数值列"
                    ) from None
                values.append(fv)
            series.append(ChartSeries(name=yc, values=values))
        _validate_chart_data(params.chart_type, labels, series)
        return labels, series

    def run(self, params: ChartGeneratorInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        artifacts_dir = context.settings.artifacts_dir
        artifacts_dir.mkdir(parents=True, exist_ok=True)

        if params.source_evidence_id:
            try:
                resolved_labels, resolved_series = self._resolve_from_evidence(params, context)
            except ValueError as exc:
                return ToolOutcome(
                    ok=False,
                    tool_name=self.name,
                    error_type="validation_error",
                    error_message=str(exc),
                    repair_hint=(
                        "请确认 source_evidence_id 来自之前成功的 sql_query/pandas_stats 结果，"
                        "x_column 与 y_columns 必须是该表真实存在的列；或改用显式 labels/series 传参。"
                    ),
                )
            params = params.model_copy(
                update={"labels": resolved_labels, "series": resolved_series}
            )

        if params.filename:
            raw_name = params.filename.strip()
            if any(tok in raw_name for tok in ("/", "\\", "..")):
                candidate = raw_name if raw_name.lower().endswith(".png") else f"{raw_name}.png"
                # 越界路径由白名单护栏直接抛 PathSecurityError（security_blocked）
                resolve_under(artifacts_dir, candidate)
                raise PathSecurityError(
                    f"非法输出文件名被拦截: {raw_name}",
                    repair_hint="filename 只能是纯文件名（字母数字下划线连字符），不能包含路径分隔符或 ..。",
                )
            stem = Path(sanitize_filename(raw_name, default="chart")).stem or "chart"
        else:
            run_part = sanitize_filename(context.run_id, default="run")[:8]
            stem = f"chart_{run_part}_{uuid4().hex[:6]}"
        filename = f"{stem}.png"
        # 路径白名单校验（越界抛出 PathSecurityError，由 Registry 映射为 security_blocked）
        target = resolve_under(artifacts_dir, filename)

        if target.exists():
            target = resolve_under(artifacts_dir, f"{stem}_{uuid4().hex[:4]}.png")
            filename = target.name

        _render_chart(params, target)

        size_kb = max(1, target.stat().st_size // 1024)
        image_url = f"/api/artifacts/{target.name}"
        chart_type_cn = _CHART_TYPE_CN.get(params.chart_type, params.chart_type)
        data: dict[str, Any] = {
            "chart_type": params.chart_type,
            "title": params.title,
            "labels": list(params.labels),
            "series": [{"name": s.name, "values": list(s.values)} for s in params.series],
            "image_url": image_url,
            "artifact_path": str(target),
            "filename": target.name,
            "description": params.description
            or f"{chart_type_cn}《{params.title}》，共 {len(params.labels)} 个分类",
        }
        summary = (
            f"已生成{chart_type_cn}《{params.title}》：{len(params.labels)} 个分类 × "
            f"{len(params.series)} 个系列，PNG 已保存（{size_kb} KB），访问地址 {image_url}"
        )
        return ToolOutcome(
            ok=True,
            tool_name=self.name,
            data=data,
            summary=summary,
            artifact_paths=[str(target)],
        )


chart_generator_tool = ChartGeneratorTool()
default_registry.register(chart_generator_tool)