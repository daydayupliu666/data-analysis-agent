"""pandas_stats 工具：在受限 AST 沙箱中执行 Pandas 统计、透视、同环比、异常值检测。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.guardrails.errors import GuardrailError
from app.guardrails.python_sandbox import execute_sandboxed
from app.schemas.tool import ToolOutcome
from app.tools.common import normalize_result
from app.tools.csv_profiler import get_dataset_info, load_table_dataframe
from app.tools.registry import BaseTool, ToolContext, ToolInput, default_registry


class PandasStatsInput(ToolInput):
    code: str = Field(
        min_length=1,
        description=(
            "合法 Python 统计代码（受 AST 沙箱约束，禁止 os/sys/open/eval 等）。"
            "预置变量：df（当前数据集 DataFrame 只读副本）、pd、np。"
            "必须把最终统计结果赋值给变量 result（支持 DataFrame / Series / dict / list / 标量）。"
            "示例：result = df.groupby('category')['revenue'].sum().sort_values(ascending=False).head(3).reset_index()"
        ),
    )
    max_rows: int = Field(default=100, ge=1, le=500, description="结果表最多返回行数")
    description: str | None = Field(default=None, description="本次统计的简要说明（用于摘要展示）")


class PandasStatsTool(BaseTool):
    name = "pandas_stats"
    version = "1.0.0"
    description = (
        "在受限沙箱中加载当前数据集为 DataFrame（变量名 df），执行自定义 Pandas 统计代码并返回结构化结果表。"
        "适合透视表、同比/环比、分位数、异常值检测（如 Z-Score / IQR）、缺失值处理、多条件衍生指标。"
    )
    when_to_use = (
        "需要复杂统计逻辑（同比/环比、增长率、异常波动检测、分位数、相关性、透视表、填充缺失值）"
        "或 SQL 难以表达的计算时使用；也可作为 sql_query 失败后的降级方案。"
    )
    when_not_to_use = (
        "不要导入系统库、读写任意文件、调用 open/eval/exec 或 to_csv 等导出函数；"
        "不要直接绘图（请把结果传给 chart_generator）；简单筛选/聚合优先用 sql_query。"
    )
    risk_level = "medium"
    is_blocking = True
    timeout_sec = 15.0
    input_model = PandasStatsInput

    def run(self, params: PandasStatsInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        db_path = context.settings.sqlite_db_path
        table_name = context.table_name
        if not table_name and context.dataset_id:
            info = get_dataset_info(db_path, context.dataset_id)
            if info is not None:
                table_name = info.table_name
        if not table_name:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message="未绑定数据集：无法加载 df",
                repair_hint="请先上传 CSV 或加载示例数据集，并在请求中提供 dataset_id。",
            )

        try:
            df = load_table_dataframe(db_path, table_name)
        except Exception as exc:  # noqa: BLE001
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"加载数据集表 {table_name} 失败: {exc}",
                repair_hint="请确认数据集已成功入库；必要时重新上传 CSV。",
            )

        try:
            result = execute_sandboxed(params.code, df)
        except GuardrailError:
            raise
        except Exception as exc:  # noqa: BLE001
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"统计代码执行出错: {type(exc).__name__}: {exc}",
                repair_hint=(
                    "请检查字段名拼写（应为清洗后的列名）、缺失值/空值处理与代码语法；"
                    "确认使用预置变量 df / pd / np，并将最终结果赋值给 result。"
                ),
            )

        if result is None:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message="统计代码未将结果赋值给 result 变量",
                repair_hint="请在代码末尾将需要输出的 DataFrame / Series / dict / 标量赋值给变量 result 后重试。",
            )

        table = normalize_result(result, max_rows=params.max_rows)
        data: dict[str, Any] = {
            "columns": table["columns"],
            "rows": table["rows"],
            "row_count": table["row_count"],
            "truncated": table["truncated"],
            "code": params.code,
            "description": params.description,
        }
        desc = (params.description or "").strip()
        summary = (
            f"pandas_stats 执行成功，返回 {table['row_count']} 行 × {len(table['columns'])} 列"
            + ("（结果已截断）" if table["truncated"] else "")
            + (f"；说明: {desc}" if desc else "")
        )
        return ToolOutcome(ok=True, tool_name=self.name, data=data, summary=summary)


pandas_stats_tool = PandasStatsTool()
default_registry.register(pandas_stats_tool)