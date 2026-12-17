"""sql_query 工具：对已入库 SQLite 表执行只读 SELECT 查询（多层只读防注入 + URI 只读连接）。"""

from __future__ import annotations

import sqlite3
from typing import Any

from pydantic import Field

from app.guardrails.sql_guard import connect_readonly, validate_readonly_sql
from app.schemas.tool import ToolOutcome
from app.tools.common import json_safe
from app.tools.csv_profiler import get_dataset_info
from app.tools.registry import BaseTool, ToolContext, ToolInput, default_registry


class SQLQueryInput(ToolInput):
    sql: str = Field(
        min_length=1,
        description=(
            "单条只读 SQLite 查询，必须以 SELECT 或 WITH 开头；禁止 DROP/DELETE/UPDATE/INSERT 等写操作，"
            "禁止使用分号拼接多条语句；表名请使用当前数据集的 SQLite 表名"
        ),
    )
    limit: int = Field(default=200, ge=1, le=1000, description="最多返回的行数（1~1000）")


class SQLQueryTool(BaseTool):
    name = "sql_query"
    version = "1.0.0"
    description = (
        "对已入库的 SQLite 数据集表执行只读 SELECT/WITH 查询，返回结构化结果表（columns / rows / row_count）。"
        "适合分组聚合、排序、过滤、Top-N、条件统计等 SQL 擅长的问题。"
    )
    when_to_use = (
        "需要对数据集做分组聚合（GROUP BY）、排序取 Top-N、条件过滤统计、多字段汇总对比时使用；"
        "SQL 聚合简单直接且可读性强。"
    )
    when_not_to_use = (
        "不要执行任何写操作（DROP/DELETE/UPDATE/INSERT/ALTER 等）；"
        "复杂统计、分位数、同比/环比计算或需要自定义 Python 逻辑时优先用 pandas_stats；"
        "不要用于绘图（请用 chart_generator）。"
    )
    risk_level = "low"
    is_blocking = True
    timeout_sec = 15.0
    input_model = SQLQueryInput

    def run(self, params: SQLQueryInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        # 1) 词法/正则校验：非法 SQL 抛出 SQLSecurityError，由 Registry 映射为 security_blocked
        safe_sql = validate_readonly_sql(params.sql)

        db_path = context.settings.sqlite_db_path
        # 若上下文未绑定 table_name，尝试从 dataset_id 补齐（仅用于提示）
        table_hint = context.table_name
        if not table_hint and context.dataset_id:
            info = get_dataset_info(db_path, context.dataset_id)
            if info is not None:
                table_hint = info.table_name

        try:
            conn = connect_readonly(db_path)
        except Exception as exc:  # noqa: BLE001
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"无法打开只读数据库连接: {exc}",
                repair_hint="请确认数据集已上传并完成入库；必要时重新上传 CSV。",
            )

        try:
            cursor = conn.execute(safe_sql)
            columns = [desc[0] for desc in (cursor.description or [])]
            fetched = cursor.fetchmany(params.limit + 1)
        except sqlite3.Error as exc:
            hint = (
                "SQL 执行失败：请检查表名、列名与 SQL 语法（SQLite 方言），"
                "确保只引用当前数据集存在的字段。"
            )
            if table_hint:
                hint += f" 当前数据集表名为 `{table_hint}`。"
            hint += " 如 SQL 持续失败，可改用 pandas_stats 完成统计。"
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"SQL 执行失败: {exc}",
                repair_hint=hint,
            )
        finally:
            conn.close()

        truncated = len(fetched) > params.limit
        rows = [[json_safe(v) for v in row] for row in fetched[: params.limit]]
        row_count = len(rows)

        data: dict[str, Any] = {
            "columns": columns,
            "rows": rows,
            "row_count": row_count,
            "truncated": truncated,
            "sql": safe_sql,
        }
        if row_count == 0:
            summary = "SQL 查询执行成功，但返回 0 行结果；请检查过滤条件或字段取值是否正确。"
        else:
            summary = (
                f"SQL 查询成功：返回 {row_count} 行 × {len(columns)} 列"
                + ("（结果已截断）" if truncated else "")
                + f"；列: {', '.join(columns[:10])}"
            )
        return ToolOutcome(ok=True, tool_name=self.name, data=data, summary=summary)


sql_query_tool = SQLQueryTool()
default_registry.register(sql_query_tool)