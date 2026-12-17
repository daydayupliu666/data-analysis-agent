"""Milestone 1：工具注册表、JSON Schema 导出、5 大核心工具 + 高风险导出工具测试。"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import Field

from app.config import Settings
from app.guardrails.hitl import HitlManager
from app.schemas.dataset import DatasetInfo
from app.schemas.tool import ToolOutcome
from app.tools import CORE_TOOL_NAMES
from app.tools.registry import (
    ToolContext,
    ToolInput,
    ToolRegistry,
    default_registry,
    tool_register,
)


class EchoInput(ToolInput):
    text: str = Field(min_length=1, description="要回显的文本")
    times: int = Field(default=1, ge=1, le=5, description="重复次数")


def _ctx(settings: Settings, info: DatasetInfo | None = None, **extra) -> ToolContext:
    return ToolContext(
        run_id="run_test",
        settings=settings,
        dataset_id=info.dataset_id if info else None,
        table_name=info.table_name if info else None,
        extra=extra,
    )


# ------------------------------------------------------------------ 注册表契约
def test_default_registry_has_all_tools_with_negative_constraints():
    names = set(default_registry.tool_names)
    assert set(CORE_TOOL_NAMES).issubset(names)
    assert "data_export" in names
    for meta in default_registry.list_metadata():
        assert meta.when_to_use, f"{meta.name} 缺少 when_to_use"
        assert meta.when_not_to_use, f"{meta.name} 缺少 when_not_to_use"
        assert meta.risk_level in {"low", "medium", "high"}
        assert meta.json_schema.get("properties"), f"{meta.name} 未导出 JSON Schema"
        assert meta.json_schema.get("type") == "object"
    export_meta = default_registry.get_metadata("data_export")
    assert export_meta is not None and export_meta.risk_level == "high"


def test_tool_register_decorator_exports_json_schema(tmp_settings):
    reg = ToolRegistry()

    @tool_register(
        name="echo_tool",
        description="回显输入文本（测试用）",
        when_to_use="单元测试验证装饰器注册",
        when_not_to_use="生产环境不要调用",
        risk_level="low",
        is_blocking=False,
        registry=reg,
    )
    def echo_tool(params: EchoInput, context: ToolContext) -> ToolOutcome:
        return ToolOutcome(
            ok=True, tool_name="echo_tool", data={"echo": params.text * params.times}
        )

    assert "echo_tool" in reg
    meta = reg.get_metadata("echo_tool")
    assert meta is not None
    assert meta.json_schema["properties"]["text"]["type"] == "string"
    assert "text" in meta.json_schema["required"]
    assert meta.json_schema["properties"]["times"]["maximum"] == 5

    outcome = asyncio.run(
        reg.execute("echo_tool", {"text": "ab", "times": 2}, ToolContext(settings=tmp_settings))
    )
    assert outcome.ok and outcome.data == {"echo": "abab"}
    assert outcome.evidence_id and outcome.evidence_id.startswith("ev_")


def test_unknown_tool_returns_validation_error(tmp_settings):
    reg = ToolRegistry()
    outcome = asyncio.run(reg.execute("not_exists", {}, ToolContext(settings=tmp_settings)))
    assert not outcome.ok
    assert outcome.error_type == "validation_error"
    assert "可用工具" in (outcome.repair_hint or "")


def test_validation_error_contains_repair_hint(tmp_settings):
    outcome = asyncio.run(
        default_registry.execute(
            "sql_query", {"sql": "SELECT 1", "limit": 99999}, ToolContext(settings=tmp_settings)
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "validation_error"
    assert "limit" in outcome.error_message
    assert "repair" in (outcome.repair_hint or "").lower() or "修正" in (outcome.repair_hint or "")
    assert "sql" in outcome.repair_hint


# ------------------------------------------------------------------ csv_profiler / sql_query
def test_csv_profiler_tool_returns_profile(tmp_settings, sample_dataset):
    outcome = asyncio.run(
        default_registry.execute(
            "csv_profiler", {"include_preview": True}, _ctx(tmp_settings, sample_dataset)
        )
    )
    assert outcome.ok, outcome.error_message
    data = outcome.data
    assert data["row_count"] == 2912
    assert data["col_count"] == 12
    assert data["missing_ratio"] == pytest.approx(0.015, abs=0.002)
    col_names = [c["name"] for c in data["columns"]]
    assert "revenue" in col_names and "channel" in col_names
    region_col = next(c for c in data["columns"] if c["name"] == "region")
    assert region_col["null_count"] > 0
    assert len(data["preview"]) == 5


def test_sql_query_top3_categories(tmp_settings, sample_dataset):
    sql = (
        "SELECT category, ROUND(SUM(revenue), 2) AS total_revenue "
        f"FROM {sample_dataset.table_name} GROUP BY category "
        "ORDER BY total_revenue DESC LIMIT 3"
    )
    outcome = asyncio.run(
        default_registry.execute("sql_query", {"sql": sql}, _ctx(tmp_settings, sample_dataset))
    )
    assert outcome.ok, outcome.error_message
    assert outcome.data["columns"] == ["category", "total_revenue"]
    assert outcome.data["row_count"] == 3
    top = [row[0] for row in outcome.data["rows"]]
    assert top == ["智能家居", "数码配件", "服饰箱包"]
    assert outcome.data["rows"][0][1] == pytest.approx(1401094.92, abs=0.05)


def test_sql_query_blocks_drop(tmp_settings, sample_dataset):
    outcome = asyncio.run(
        default_registry.execute(
            "sql_query", {"sql": "DROP TABLE sales"}, _ctx(tmp_settings, sample_dataset)
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "security_blocked"
    assert outcome.repair_hint


def test_sql_query_bad_column_returns_execution_error(tmp_settings, sample_dataset):
    outcome = asyncio.run(
        default_registry.execute(
            "sql_query",
            {"sql": f"SELECT profit_tax_2099 FROM {sample_dataset.table_name} LIMIT 5"},
            _ctx(tmp_settings, sample_dataset),
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "execution_error"
    assert sample_dataset.table_name in (outcome.repair_hint or "")


# ------------------------------------------------------------------ pandas_stats
def test_pandas_stats_sandboxed_groupby(tmp_settings, sample_dataset):
    code = (
        "t = df.groupby('region')['revenue'].sum().sort_values(ascending=False).reset_index()\n"
        "t.columns = ['region', 'total_revenue']\n"
        "result = t"
    )
    outcome = asyncio.run(
        default_registry.execute(
            "pandas_stats",
            {"code": code, "description": "区域销售额汇总"},
            _ctx(tmp_settings, sample_dataset),
        )
    )
    assert outcome.ok, outcome.error_message
    assert outcome.data["columns"] == ["region", "total_revenue"]
    assert outcome.data["row_count"] == 5
    assert outcome.data["rows"][0][1] > 0


def test_pandas_stats_requires_result_assignment(tmp_settings, sample_dataset):
    outcome = asyncio.run(
        default_registry.execute(
            "pandas_stats",
            {"code": "x = df['revenue'].sum()"},
            _ctx(tmp_settings, sample_dataset),
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "execution_error"
    assert "result" in (outcome.repair_hint or "")


# ------------------------------------------------------------------ decimal_calculator
def test_decimal_calculator_exact_precision():
    outcome = asyncio.run(
        default_registry.execute(
            "decimal_calculator",
            {"operation": "add", "operands": ["0.1", "0.2"]},
        )
    )
    assert outcome.ok, outcome.error_message
    assert outcome.data["result"] == "0.3"
    assert outcome.data["exact_decimal"] is True


def test_decimal_calculator_growth_rate_and_expression():
    growth = asyncio.run(
        default_registry.execute(
            "decimal_calculator",
            {"operation": "growth_rate", "old_value": "1100", "new_value": "1234.5", "round_places": 2},
        )
    )
    assert growth.ok, growth.error_message
    assert growth.data["result"] == "12.23"

    expr = asyncio.run(
        default_registry.execute(
            "decimal_calculator",
            {"operation": "expression", "expression": "(1234.5-1100)/1100*100", "round_places": 4},
        )
    )
    assert expr.ok, expr.error_message
    assert expr.data["result"] == "12.2273"


def test_decimal_calculator_divide_by_zero():
    outcome = asyncio.run(
        default_registry.execute(
            "decimal_calculator", {"operation": "divide", "operands": ["1", "0"]}
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "execution_error"
    assert "0" in (outcome.repair_hint or "") or "除数" in outcome.error_message


def test_decimal_calculator_rejects_unsafe_expression():
    # 字符白名单应拒绝 __import__ 等注入，返回结构化 validation_error
    outcome = asyncio.run(
        default_registry.execute(
            "decimal_calculator",
            {"operation": "expression", "expression": "__import__('os').system('x')"},
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "validation_error"
    assert "expression" in (outcome.error_message + (outcome.repair_hint or ""))


# ------------------------------------------------------------------ chart_generator
def test_chart_generator_explicit_bar(tmp_settings):
    settings = tmp_settings
    outcome = asyncio.run(
        default_registry.execute(
            "chart_generator",
            {
                "chart_type": "bar",
                "title": "各区域销售额",
                "labels": ["华东", "华南", "华北"],
                "series": [{"name": "销售额", "values": [10.5, 20.3, 7.2]}],
                "x_label": "区域",
                "y_label": "销售额（元）",
            },
            ToolContext(run_id="run_chart", settings=settings),
        )
    )
    assert outcome.ok, outcome.error_message
    data = outcome.data
    assert data["image_url"] == f"/api/artifacts/{data['filename']}"
    target = Path(data["artifact_path"])
    assert target.is_file() and target.suffix == ".png"
    assert target.stat().st_size > 1000
    assert Path(target).resolve().is_relative_to(settings.artifacts_dir.resolve())


def test_chart_generator_source_evidence_mode(tmp_settings, sample_dataset):
    settings = tmp_settings
    ctx = _ctx(settings, sample_dataset)
    sql_out = asyncio.run(
        default_registry.execute(
            "sql_query",
            {
                "sql": (
                    "SELECT channel, ROUND(SUM(revenue), 2) AS total_revenue "
                    f"FROM {sample_dataset.table_name} GROUP BY channel ORDER BY total_revenue DESC"
                )
            },
            ctx,
        )
    )
    assert sql_out.ok and sql_out.evidence_id
    ctx.extra["evidence_map"] = {
        sql_out.evidence_id: {"columns": sql_out.data["columns"], "rows": sql_out.data["rows"]}
    }
    chart_out = asyncio.run(
        default_registry.execute(
            "chart_generator",
            {
                "chart_type": "bar",
                "title": "各渠道销售额",
                "source_evidence_id": sql_out.evidence_id,
                "x_column": "channel",
                "y_columns": ["total_revenue"],
            },
            ctx,
        )
    )
    assert chart_out.ok, chart_out.error_message
    assert chart_out.data["labels"] == [row[0] for row in sql_out.data["rows"]]
    assert chart_out.data["series"][0]["values"] == [row[1] for row in sql_out.data["rows"]]
    assert Path(chart_out.data["artifact_path"]).is_file()


def test_chart_generator_source_missing_evidence_validation_error(tmp_settings):
    outcome = asyncio.run(
        default_registry.execute(
            "chart_generator",
            {
                "chart_type": "bar",
                "title": "无证据",
                "source_evidence_id": "ev_not_exist",
                "x_column": "a",
                "y_columns": ["b"],
            },
            ToolContext(run_id="run_chart2", settings=tmp_settings, extra={"evidence_map": {}}),
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "validation_error"
    assert "evidence_id" in (outcome.repair_hint or "")


def test_chart_generator_blocks_path_traversal_filename(tmp_settings):
    outcome = asyncio.run(
        default_registry.execute(
            "chart_generator",
            {
                "chart_type": "pie",
                "title": "越界测试",
                "labels": ["A", "B"],
                "series": [{"name": "s", "values": [1, 2]}],
                "filename": "../../evil.png",
            },
            ToolContext(run_id="run_chart3", settings=tmp_settings),
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "security_blocked"
    assert not (tmp_settings.artifacts_dir.parent.parent / "evil.png").exists()


def test_chart_generator_pie_rejects_multiple_series(tmp_settings):
    outcome = asyncio.run(
        default_registry.execute(
            "chart_generator",
            {
                "chart_type": "pie",
                "title": "多系列饼图",
                "labels": ["A", "B"],
                "series": [
                    {"name": "s1", "values": [1, 2]},
                    {"name": "s2", "values": [2, 1]},
                ],
            },
            ToolContext(run_id="run_chart4", settings=tmp_settings),
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "validation_error"


# ------------------------------------------------------------------ data_export + HITL
def test_data_export_requires_hitl_rejected(tmp_settings, sample_dataset):
    hitl = HitlManager(db_path=tmp_settings.sqlite_db_path, timeout_sec=5.0)
    reg = ToolRegistry(hitl_manager=hitl)
    reg.register(default_registry.get("data_export"))

    async def scenario():
        events = []

        async def emit(event_type, payload):
            events.append((event_type, payload))
            if event_type == "hitl_required":
                hitl.respond(payload["approval_id"], False, "测试拒绝导出")

        outcome = await reg.execute(
            "data_export",
            {"format": "csv", "scope": "full", "reason": "测试"},
            _ctx(tmp_settings, sample_dataset),
            emit=emit,
        )
        return outcome, events

    outcome, events = asyncio.run(scenario())
    assert not outcome.ok
    assert outcome.error_type == "hitl_rejected"
    types = [e[0] for e in events]
    assert types == ["hitl_required", "hitl_resolved"]
    assert events[1][1]["approved"] is False
    assert not list((tmp_settings.data_dir / "exports").glob("*.csv"))


def test_data_export_requires_hitl_approved(tmp_settings, sample_dataset):
    hitl = HitlManager(db_path=tmp_settings.sqlite_db_path, timeout_sec=5.0)
    reg = ToolRegistry(hitl_manager=hitl)
    reg.register(default_registry.get("data_export"))

    async def scenario():
        events = []

        async def emit(event_type, payload):
            events.append((event_type, payload))
            if event_type == "hitl_required":
                hitl.respond(payload["approval_id"], True, "测试批准")

        outcome = await reg.execute(
            "data_export",
            {"format": "csv", "scope": "full", "reason": "测试导出"},
            _ctx(tmp_settings, sample_dataset),
            emit=emit,
        )
        return outcome, events

    outcome, events = asyncio.run(scenario())
    assert outcome.ok, outcome.error_message
    assert [e[0] for e in events] == ["hitl_required", "hitl_resolved"]
    target = Path(outcome.data["artifact_path"])
    assert target.is_file()
    assert outcome.data["row_count"] == 2912
    assert target.resolve().is_relative_to((tmp_settings.data_dir / "exports").resolve())