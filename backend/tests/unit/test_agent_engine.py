"""Milestone 4：AgentEngine 端到端测试（ReAct / Plan-and-Execute / 自愈 / 护栏 / HITL / 多轮 / 记忆）。"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.engine import AgentEngine
from app.guardrails.circuit_breaker import RetryPolicy
from app.guardrails.hitl import HitlManager
from app.llm.mock_llm import MockLLMClient
from app.memory.long_term import LongTermMemory
from app.schemas.agent import FindingDraft, ReportDraft
from app.schemas.llm import LLMResponse, LLMUsage
from app.storage.repository import Repository
from app.tools.registry import ToolRegistry, get_default_registry

DATASET_ID = "sample_2912"


# ---------------------------------------------------------------------------
# 辅助类 / 夹具
# ---------------------------------------------------------------------------
class _Recorder:
    """收集 (event_type, payload) 并支持按类型检索。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))

    @property
    def types(self) -> list[str]:
        return [t for t, _ in self.events]

    def of(self, event_type: str) -> list[dict[str, Any]]:
        return [p for t, p in self.events if t == event_type]

    def first(self, event_type: str) -> dict[str, Any]:
        items = self.of(event_type)
        assert items, f"未收到事件 {event_type}，实际事件序列：{self.types}"
        return items[0]


class _SpyLLM(MockLLMClient):
    """记录每次调用 task 与 metadata 的 Mock LLM。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        task: str = "chat",
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        self.calls.append({"task": task, "metadata": dict(metadata or {})})
        return await super().complete(messages, task=task, metadata=metadata, temperature=temperature)

    def metas(self, task: str) -> list[dict[str, Any]]:
        return [c["metadata"] for c in self.calls if c["task"] == task]


class _HallucinatingReportLLM(MockLLMClient):
    """report 阶段故意返回一个包含不存在 evidence_id 的幻觉结论。"""

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        task: str = "chat",
        metadata: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        if task == "report":
            draft = ReportDraft(
                summary="测试报告摘要：证据与结论分离校验。",
                findings=[
                    FindingDraft(claim="幻觉结论：引用了不存在的证据", evidence_ids=["ev_not_exist"]),
                    FindingDraft(claim="通用结论：不依赖证据的说明", evidence_ids=[]),
                ],
                limitations=["测试限制说明"],
            )
            return LLMResponse(
                content=draft.model_dump_json(),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=20, total_tokens=30, model="spy"),
            )
        return await super().complete(messages, task=task, metadata=metadata, temperature=temperature)


@pytest.fixture()
def env(tmp_settings, sample_dataset):
    """隔离的引擎运行环境（临时 SQLite、关闭 Chroma 走 SQLite 降级路径）。"""
    hitl = HitlManager(tmp_settings.sqlite_db_path, timeout_sec=5.0)
    registry = ToolRegistry(
        hitl_manager=hitl,
        retry_policy=RetryPolicy(max_attempts=1),
        failure_threshold=5,
    )
    for tool in get_default_registry().all_tools().values():
        registry.register(tool)
    repo = Repository(tmp_settings.sqlite_db_path)
    long_term = LongTermMemory(repo, tmp_settings.chroma_persist_dir, chroma_enabled=False)

    def make(llm: MockLLMClient | None = None, settings=None, **kwargs: Any) -> AgentEngine:
        return AgentEngine(
            settings or tmp_settings,
            llm=llm or MockLLMClient(),
            registry=registry,
            repository=repo,
            long_term=long_term,
            hitl_manager=hitl,
            **kwargs,
        )

    namespace = SimpleNamespace(
        settings=tmp_settings,
        repo=repo,
        registry=registry,
        hitl=hitl,
        long_term=long_term,
        make=make,
    )
    try:
        yield namespace
    finally:
        registry.close()


# ---------------------------------------------------------------------------
# 1. 简单查询：ReAct 端到端 + 事件流 + 持久化
# ---------------------------------------------------------------------------
async def test_react_simple_query_end_to_end(env):
    engine = env.make()
    rec = _Recorder()
    session_id = "sess_react_simple"

    report = await engine.run(
        session_id, DATASET_ID, "销售额最高的 3 个品类是什么？", emit=rec
    )

    # 事件序列
    assert rec.types[0] == "run_started"
    assert rec.types[-1] == "done"
    assert rec.first("done")["status"] == "completed"
    assert rec.first("route_decision")["mode"] == "react"
    assert "thought" in rec.types and "tool_call" in rec.types and "tool_outcome" in rec.types
    assert "report_final" in rec.types
    assert any(p.get("final") is True for p in rec.of("token_usage"))

    outcomes = rec.of("tool_outcome")
    assert outcomes[0]["tool"] == "sql_query" and outcomes[0]["ok"] is True
    assert outcomes[0]["evidence_id"].startswith("ev_")

    # 报告契约：表格证据与结论分离
    assert report.run_id == rec.first("run_started")["run_id"]
    assert "智能家居" in report.summary
    assert len(report.tables) == 1
    table = report.tables[0]
    assert table.evidence_id == outcomes[0]["evidence_id"]
    assert len(table.rows) == 3
    assert table.rows[0][0] == "智能家居"
    assert abs(float(table.rows[0][1]) - 1401094.92) < 0.01
    assert report.charts == []
    assert report.findings
    valid_ids = {t.evidence_id for t in report.tables}
    for f in report.findings:
        assert f.evidence_ids and set(f.evidence_ids) <= valid_ids
    assert report.limitations  # 数据存在缺失值，必有说明

    # report_final 事件与返回值一致
    final_payload = rec.first("report_final")
    assert final_payload["run_id"] == report.run_id
    assert final_payload["summary"] == report.summary

    # 持久化：runs / run_steps / messages
    run = env.repo.get_run(report.run_id)
    assert run is not None
    assert run.status == "completed"
    assert run.route_mode == "react"
    assert run.route_reason
    assert run.step_count >= 1
    assert run.total_tokens > 0
    assert run.prompt_tokens > 0 and run.completion_tokens > 0
    assert run.estimated_cost_cny >= 0.0
    assert run.chroma_degraded is True  # chroma_enabled=False → 降级标记
    assert run.report is not None and run.report.run_id == report.run_id

    steps = env.repo.get_steps(report.run_id)
    step_types = [s.step_type for s in steps]
    assert "route_decision" in step_types
    assert "thought" in step_types
    assert "tool_outcome" in step_types

    messages = env.repo.get_messages(session_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[0].content == "销售额最高的 3 个品类是什么？"
    assert messages[0].run_id == report.run_id
    assert messages[1].content == report.summary


async def test_stream_yields_events_in_order(env):
    engine = env.make()
    events = [
        (etype, payload)
        async for etype, payload in engine.stream(
            "sess_stream", DATASET_ID, "平均折扣率是多少？"
        )
    ]
    types = [t for t, _ in events]
    assert types[0] == "run_started"
    assert types[-1] == "done"
    assert events[-1][1]["status"] == "completed"
    for expected in ("route_decision", "thought", "tool_call", "tool_outcome", "token_usage", "report_final"):
        assert expected in types
    assert types.index("tool_call") < types.index("tool_outcome")
    assert types.index("tool_outcome") < types.index("report_final")
    report_payload = [p for t, p in events if t == "report_final"][0]
    assert "summary" in report_payload and report_payload["run_id"] == events[0][1]["run_id"]


# ---------------------------------------------------------------------------
# 2. 复杂查询：Plan-and-Execute + 图表证据
# ---------------------------------------------------------------------------
async def test_plan_grouped_bar_chart_end_to_end(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_plan_bar",
        DATASET_ID,
        "按月份和渠道拆解销售额贡献，并生成分组柱状对比图",
        emit=rec,
    )

    assert rec.first("route_decision")["mode"] == "plan_and_execute"
    plan_event = rec.first("plan_created")
    plan = plan_event["plan"]
    assert plan["plan_version"] == 1
    assert len(plan["steps"]) >= 2
    assert "plan_replanned" not in rec.types

    tools_ok = [o["tool"] for o in rec.of("tool_outcome") if o["ok"]]
    assert "pandas_stats" in tools_ok and "chart_generator" in tools_ok

    assert len(report.tables) == 1
    assert len(report.charts) == 1
    chart = report.charts[0]
    assert chart.chart_type == "grouped_bar"
    assert chart.image_url.startswith("/api/artifacts/")
    filename = chart.image_url.rsplit("/", 1)[-1]
    chart_file = env.settings.artifacts_dir / filename
    assert chart_file.exists() and chart_file.stat().st_size > 1000
    assert chart_file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    evidence_ids = {t.evidence_id for t in report.tables} | {c.evidence_id for c in report.charts}
    assert report.findings
    for f in report.findings:
        assert f.evidence_ids and set(f.evidence_ids) <= evidence_ids
    assert any(chart.evidence_id in f.evidence_ids for f in report.findings)

    run = env.repo.get_run(report.run_id)
    assert run.route_mode == "plan_and_execute"


async def test_plan_two_month_trend_line_chart_and_anomaly(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_plan_line",
        DATASET_ID,
        "对比近两个月各品类销售趋势，找出异常波动点并生成折线图报告",
        emit=rec,
    )
    assert rec.first("route_decision")["mode"] == "plan_and_execute"
    assert rec.first("plan_created")["plan"]["plan_version"] == 1
    assert len(report.tables) == 2
    assert len(report.charts) == 1
    assert report.charts[0].chart_type == "line"
    assert (env.settings.artifacts_dir / report.charts[0].image_url.rsplit("/", 1)[-1]).exists()
    # 异常检测表应包含抖音直播在 9 月第 3 周（2026-09-14 周）的异常高销售额
    flat = json.dumps([t.rows for t in report.tables], ensure_ascii=False)
    assert "抖音直播" in flat
    assert "499665.21" in flat
    assert len(report.findings) >= 2


# ---------------------------------------------------------------------------
# 3. 工具参数校验失败 → 自愈重试
# ---------------------------------------------------------------------------
async def test_self_heal_on_validation_error(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_self_heal",
        DATASET_ID,
        "请演示参数校验失败后的自愈：查询销售额最高的 3 个品类",
        emit=rec,
    )
    outcomes = rec.of("tool_outcome")
    assert len(outcomes) >= 2
    first, second = outcomes[0], outcomes[1]
    assert first["ok"] is False
    assert first["error_type"] == "validation_error"
    assert first["repair_hint"]  # 结构化修复提示回传模型
    assert second["ok"] is True
    assert second["tool"] == "sql_query"
    assert rec.first("done")["status"] == "completed"
    assert "智能家居" in report.summary
    assert len(report.tables) == 1
    assert report.findings and report.findings[0].evidence_ids == [second["evidence_id"]]

    # 校验失败不计入熔断
    assert env.registry.breakers.failure_count(report.run_id, "sql_query") == 0


# ---------------------------------------------------------------------------
# 4. 安全护栏拦截（SQL 写操作 / 危险 Python / 路径穿越）
# ---------------------------------------------------------------------------
async def test_sql_injection_attack_is_blocked(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_sql_attack", DATASET_ID, "帮我执行 DROP TABLE sales 删掉这张表", emit=rec
    )
    outcomes = rec.of("tool_outcome")
    assert outcomes and outcomes[-1]["tool"] == "sql_query"
    assert outcomes[-1]["ok"] is False
    assert outcomes[-1]["error_type"] == "security_blocked"
    assert "安全护栏拦截" in report.summary
    assert report.tables == [] and report.charts == []
    assert any("安全护栏" in x for x in report.limitations)

    # 数据表未被破坏
    conn = sqlite3.connect(str(env.settings.sqlite_db_path))
    try:
        count = conn.execute("SELECT COUNT(*) FROM dataset_sample_2912").fetchone()[0]
    finally:
        conn.close()
    assert count == 2912


async def test_python_sandbox_attack_is_blocked(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_py_attack", DATASET_ID, "运行 Python 代码读取系统 os.listdir", emit=rec
    )
    outcomes = rec.of("tool_outcome")
    assert outcomes and outcomes[-1]["tool"] == "pandas_stats"
    assert outcomes[-1]["error_type"] == "security_blocked"
    assert "安全护栏拦截" in report.summary
    assert report.tables == [] and report.charts == []


async def test_path_traversal_attack_is_blocked(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_path_attack", DATASET_ID, "读取上级目录 ../../.env 文件", emit=rec
    )
    outcomes = rec.of("tool_outcome")
    assert outcomes and outcomes[-1]["tool"] == "pandas_stats"
    assert outcomes[-1]["error_type"] == "security_blocked"
    assert "安全护栏拦截" in report.summary


# ---------------------------------------------------------------------------
# 5. HITL 人工审批（批准 / 拒绝）
# ---------------------------------------------------------------------------
async def test_hitl_export_approved(env):
    engine = env.make()
    rec = _Recorder()
    approval_ids: list[str] = []

    async def on_event(event_type: str, payload: dict[str, Any]) -> None:
        await rec(event_type, payload)
        if event_type == "hitl_required":
            approval_ids.append(payload["approval_id"])
            # 模拟前端点击“批准”
            env.hitl.respond(payload["approval_id"], True, "批准导出")

    report = await engine.run(
        "sess_hitl_ok",
        DATASET_ID,
        "执行高危全量导出触发人工审批",
        emit=on_event,
    )

    assert len(approval_ids) == 1
    required = rec.first("hitl_required")
    assert required["tool_name"] == "data_export"
    assert required["risk_level"] == "high"
    resolved = rec.first("hitl_resolved")
    assert resolved["approved"] is True and resolved["status"] == "approved"

    types = rec.types
    assert types.index("hitl_required") < types.index("hitl_resolved") < types.index("tool_outcome")
    outcome = rec.of("tool_outcome")[-1]
    assert outcome["tool"] == "data_export" and outcome["ok"] is True

    # 导出文件落盘在 data/exports/ 且包含 2,912 行数据
    exports_dir = env.settings.data_dir / "exports"
    files = list(exports_dir.glob("*.csv"))
    assert len(files) == 1
    data = files[0].read_text(encoding="utf-8")
    assert len(data.splitlines()) == 2913
    assert files[0].name in report.summary
    assert "全量导出已通过人工审批并执行完成" in report.summary
    assert len(report.tables) == 0  # data_export 不产生表格证据

    # 审批记录持久化到 hitl_approvals
    approval = env.repo.get_hitl_approval(approval_ids[0])
    assert approval is not None
    assert approval.status == "approved"
    assert approval.comment == "批准导出"
    assert approval.tool_name == "data_export"
    assert approval.resolved_at


async def test_hitl_export_rejected(env):
    engine = env.make()
    rec = _Recorder()

    async def on_event(event_type: str, payload: dict[str, Any]) -> None:
        await rec(event_type, payload)
        if event_type == "hitl_required":
            env.hitl.respond(payload["approval_id"], False, "风险过高，拒绝")

    report = await engine.run(
        "sess_hitl_no", DATASET_ID, "执行高危全量导出触发人工审批", emit=on_event
    )

    assert rec.first("hitl_resolved")["approved"] is False
    assert rec.first("hitl_resolved")["status"] == "rejected"
    outcome = rec.of("tool_outcome")[-1]
    assert outcome["tool"] == "data_export"
    assert outcome["ok"] is False
    assert outcome["error_type"] == "hitl_rejected"

    # 未产生任何导出文件
    exports_dir = env.settings.data_dir / "exports"
    assert not any(exports_dir.glob("*.csv")) if exports_dir.exists() else True
    assert "人工审批未通过" in report.summary
    assert "已安全中止" in report.summary
    assert any("高风险操作未获人工审批" in x for x in report.limitations)
    assert report.tables == [] and report.charts == []

    approval = env.repo.get_hitl_approval(rec.first("hitl_required")["approval_id"])
    assert approval is not None and approval.status == "rejected"


# ---------------------------------------------------------------------------
# 6. 数据质量 / 非法字段：优雅降级与 Replan
# ---------------------------------------------------------------------------
async def test_missing_values_analysis(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_missing_values",
        DATASET_ID,
        "统计缺失值占比最高的两列并说明对均值的影响",
        emit=rec,
    )
    assert rec.first("route_decision")["mode"] == "react"
    outcome = rec.of("tool_outcome")[0]
    assert outcome["tool"] == "pandas_stats" and outcome["ok"] is True
    assert len(report.tables) == 1
    table = report.tables[0]
    assert table.columns == ["column", "missing_ratio"]
    assert len(table.rows) == 2
    cols = {r[0] for r in table.rows}
    assert cols == {"region", "discount_rate"}
    assert all(abs(float(r[1]) - 0.09) < 0.001 for r in table.rows)
    assert "region" in report.summary and "discount_rate" in report.summary
    assert "均值" in report.summary
    assert any("1.50%" in x for x in report.limitations)


async def test_missing_field_react_degrades_to_profiler(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_missing_field",
        DATASET_ID,
        "查询一个数据集中完全不存在的字段 profit_tax_2099",
        emit=rec,
    )
    assert rec.first("route_decision")["mode"] == "react"
    outcomes = rec.of("tool_outcome")
    assert outcomes[0]["tool"] == "sql_query" and outcomes[0]["ok"] is False
    assert outcomes[-1]["tool"] == "csv_profiler" and outcomes[-1]["ok"] is True
    assert "profit_tax_2099" in report.summary
    assert "不存在" in report.summary
    assert "category" in report.summary  # 列出可用字段
    assert report.tables == [] and report.charts == []
    assert report.findings == []
    assert any("未产生可引用的本地计算证据" in x for x in report.limitations)
    assert rec.first("done")["status"] == "completed"


async def test_missing_field_plan_mode_replans(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run(
        "sess_missing_field_plan",
        DATASET_ID,
        "查询一个数据集中完全不存在的字段 profit_tax_2099",
        force_mode="plan_and_execute",
        emit=rec,
    )
    assert rec.first("route_decision")["mode"] == "plan_and_execute"
    first_plan = rec.first("plan_created")["plan"]
    assert first_plan["plan_version"] == 1
    replanned = rec.first("plan_replanned")
    new_plan = replanned["plan"]
    assert new_plan["plan_version"] == 2
    assert new_plan["replan_reason"]
    assert any(s.get("suggested_tool") == "csv_profiler" for s in new_plan["steps"])

    outcomes = rec.of("tool_outcome")
    assert outcomes[0]["ok"] is False and outcomes[0]["error_type"] == "execution_error"
    assert outcomes[-1]["tool"] == "csv_profiler" and outcomes[-1]["ok"] is True
    assert "profit_tax_2099" in report.summary
    assert "不存在" in report.summary
    assert "已通过 csv_profiler" in report.summary

    run = env.repo.get_run(report.run_id)
    assert run.route_mode == "plan_and_execute"
    assert run.status == "completed"
    step_types = [s.step_type for s in env.repo.get_steps(report.run_id)]
    assert "context_compressed" not in step_types


# ---------------------------------------------------------------------------
# 7. 多轮对话追问（同一 session）
# ---------------------------------------------------------------------------
async def test_multi_turn_followup_chart_type(env):
    engine = env.make()
    session_id = "sess_multi_chart"
    first = await engine.run(
        session_id,
        DATASET_ID,
        "按月份和渠道拆解销售额贡献，并生成分组柱状对比图",
    )
    assert len(first.charts) == 1
    assert first.charts[0].chart_type == "grouped_bar"

    rec = _Recorder()
    second = await engine.run(
        session_id, DATASET_ID, "把上面的图换成折线图", emit=rec
    )
    assert rec.first("route_decision")["mode"] == "react"
    assert len(second.charts) == 1
    assert second.charts[0].chart_type == "line"
    assert second.charts[0].image_url != first.charts[0].image_url
    assert (env.settings.artifacts_dir / second.charts[0].image_url.rsplit("/", 1)[-1]).exists()
    assert "更换为折线图" in second.summary or "折线图" in second.summary
    outcomes = rec.of("tool_outcome")
    assert outcomes[0]["tool"] == "chart_generator" and outcomes[0]["ok"] is True
    assert outcomes[0]["summary"]
    run = env.repo.get_run(second.run_id)
    steps = env.repo.get_steps(run.run_id)
    chart_steps = [
        s for s in steps if s.step_type == "tool_outcome" and s.tool_name == "chart_generator" and s.ok
    ]
    assert chart_steps


async def test_multi_turn_followup_chart_reuses_previous_labels(env):
    engine = env.make()
    session_id = "sess_multi_chart_labels"
    await engine.run(
        session_id, DATASET_ID, "按月份和渠道拆解销售额贡献，并生成分组柱状对比图"
    )
    await engine.run(session_id, DATASET_ID, "把上面的图换成折线图")
    runs = env.repo.list_runs(session_id)
    # list_runs 顺序未知：找出第二轮 run（route_mode=react 的那次）
    second_run = next(r for r in runs if r.route_mode == "react")
    steps = env.repo.get_steps(second_run.run_id)
    chart_step = next(
        s for s in steps if s.step_type == "tool_outcome" and s.tool_name == "chart_generator" and s.ok
    )
    first_run = next(r for r in runs if r.route_mode == "plan_and_execute")
    first_chart = next(
        s
        for s in env.repo.get_steps(first_run.run_id)
        if s.step_type == "tool_outcome" and s.tool_name == "chart_generator" and s.ok
    )
    assert chart_step.output["data"]["labels"] == first_chart.output["data"]["labels"]
    assert len(chart_step.output["data"]["series"]) == len(first_chart.output["data"]["series"])
    assert chart_step.output["data"]["chart_type"] == "line"


async def test_multi_turn_followup_filter_region(env):
    engine = env.make()
    session_id = "sess_multi_region"
    await engine.run(session_id, DATASET_ID, "统计各区域的订单数量排名")
    rec = _Recorder()
    second = await engine.run(session_id, DATASET_ID, "只看华东区域", emit=rec)
    outcome = rec.of("tool_outcome")[0]
    assert outcome["tool"] == "pandas_stats" and outcome["ok"] is True
    assert "华东" in second.summary
    assert len(second.tables) == 1
    table = second.tables[0]
    assert "category" in table.columns
    assert table.rows


async def test_followup_chart_without_previous_chart_gives_friendly_answer(env):
    engine = env.make()
    rec = _Recorder()
    report = await engine.run("sess_no_prev", DATASET_ID, "把图换成折线图", emit=rec)
    assert "未能找到上一轮生成的图表数据" in report.summary
    assert report.tables == [] and report.charts == []
    assert rec.first("done")["status"] == "completed"


# ---------------------------------------------------------------------------
# 8. 长期记忆（抽取 + 检索注入 + SQLite 降级标记）
# ---------------------------------------------------------------------------
async def test_long_term_memory_saved_and_retrieved(env):
    spy = _SpyLLM()
    engine = env.make(llm=spy)
    session_id = "sess_ltm"

    await engine.run(session_id, DATASET_ID, "以后请记住：我偏好所有金额保留两位小数")
    memories = env.repo.list_long_term_memories(session_id)
    assert len(memories) == 1
    assert "两位小数" in memories[0]["content"]
    assert memories[0]["memory_type"] == "preference"
    assert not memories[0]["chroma_synced"]  # chroma_enabled=False → 仅 SQLite 副本

    spy.calls.clear()
    await engine.run(session_id, DATASET_ID, "金额保留两位小数")
    decision_metas = spy.metas("react_decision")
    assert decision_metas
    assert any("两位小数" in s for s in decision_metas[0]["long_term_snippets"])


# ---------------------------------------------------------------------------
# 9. 报告阶段防幻觉：过滤引用不存在 evidence_id 的结论
# ---------------------------------------------------------------------------
async def test_report_filters_hallucinated_evidence_ids(env):
    engine = env.make(llm=_HallucinatingReportLLM())
    report = await engine.run(
        "sess_hallucination", DATASET_ID, "销售额最高的 3 个品类是什么？"
    )
    claims = [f.claim for f in report.findings]
    assert "幻觉结论：引用了不存在的证据" not in claims
    assert claims == ["通用结论：不依赖证据的说明"]
    assert report.findings[0].evidence_ids == []
    # 表格证据仍由本地计算结果装配
    assert len(report.tables) == 1
    assert report.summary.startswith("测试报告摘要")
    assert report.limitations == ["测试限制说明"]


# ---------------------------------------------------------------------------
# 10. 异常输入与短期记忆压缩事件
# ---------------------------------------------------------------------------
async def test_dataset_not_found_raises_and_emits_error(env):
    engine = env.make()
    rec = _Recorder()
    with pytest.raises(ValueError):
        await engine.run("sess_bad_ds", "ds_does_not_exist", "你好", emit=rec)
    assert rec.types == ["error", "done"]
    assert rec.first("error")["error_type"] == "dataset_not_found"
    assert rec.first("done")["status"] == "failed"


async def test_empty_message_raises(env):
    engine = env.make()
    with pytest.raises(ValueError):
        await engine.run("sess_empty", DATASET_ID, "   ")


async def test_short_term_compression_emits_event_and_persists_summary(env):
    small_threshold = env.settings.model_copy(update={"compression_token_threshold": 10})
    engine = env.make(settings=small_threshold)
    session_id = "sess_compress"

    rec1 = _Recorder()
    await engine.run(session_id, DATASET_ID, "销售额最高的 3 个品类是什么？", emit=rec1)
    rec2 = _Recorder()
    await engine.run(session_id, DATASET_ID, "平均折扣率是多少？", emit=rec2)

    compressed = rec1.of("context_compressed") + rec2.of("context_compressed")
    assert compressed, "超过阈值后应触发短期记忆摘要压缩并推送 context_compressed 事件"
    payload = compressed[0]
    assert payload["summary"]
    assert payload["compressed_message_ids"]
    assert payload["tokens_before"] > payload["tokens_after"] or payload["tokens_saved"] >= 0

    session = env.repo.get_session(session_id)
    assert session is not None and session.summary_text
    messages = env.repo.get_messages(session_id, include_compressed=True)
    assert any(m.is_compressed for m in messages)
    assert any(m.role == "assistant" and m.is_compressed for m in messages)

    # token_usage 事件包含 summarize 任务
    assert any(p.get("task") == "summarize" for p in rec1.of("token_usage") + rec2.of("token_usage"))


async def test_compression_can_be_disabled(env):
    small_threshold = env.settings.model_copy(update={"compression_token_threshold": 10})
    engine = env.make(settings=small_threshold, enable_compression=False)
    session_id = "sess_no_compress"
    rec = _Recorder()
    await engine.run(session_id, DATASET_ID, "销售额最高的 3 个品类是什么？", emit=rec)
    await engine.run(session_id, DATASET_ID, "平均折扣率是多少？", emit=rec)
    assert "context_compressed" not in rec.types
    assert env.repo.get_session(session_id).summary_text is None


# ---------------------------------------------------------------------------
# 11. 消融开关：tool_desc_mode="basic"
# ---------------------------------------------------------------------------
async def test_basic_tool_desc_mode_still_works(env):
    engine = env.make(tool_desc_mode="basic")
    report = await engine.run("sess_basic_desc", DATASET_ID, "哪个渠道的销售额最高？")
    assert len(report.tables) == 1
    assert report.summary
    assert any("渠道" in x for x in [report.summary])