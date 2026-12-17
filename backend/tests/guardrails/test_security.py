"""Milestone 2：纵深安全护栏测试（SQL 防注入 / AST 沙箱 / 路径白名单 / 重试熔断 / HITL）。"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pandas as pd
import pytest
from pydantic import Field

from app.guardrails.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    RetryPolicy,
    retryable,
    with_retry,
)
from app.guardrails.errors import (
    PathSecurityError,
    SandboxSecurityError,
    SandboxSyntaxError,
    SQLSecurityError,
)
from app.guardrails.hitl import HitlManager, evaluate_hitl_risk
from app.guardrails.path_guard import resolve_under, sanitize_filename
from app.guardrails.python_sandbox import execute_sandboxed, validate_code
from app.guardrails.sql_guard import connect_readonly, validate_readonly_sql
from app.schemas.tool import ToolOutcome
from app.tools.registry import ToolContext, ToolInput, ToolRegistry, default_registry, tool_register


# ------------------------------------------------------------------ SQL 防注入
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM t WHERE a = 1;",
        "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
        "select category, sum(revenue) from t group by category -- 行注释",
        "SELECT 1 /* 块注释 */",
    ],
)
def test_sql_guard_allows_readonly(sql):
    cleaned = validate_readonly_sql(sql)
    assert cleaned.upper().startswith(("SELECT", "WITH"))
    assert not cleaned.endswith(";")


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE sales",
        "DELETE FROM sales",
        "UPDATE sales SET revenue = 0",
        "INSERT INTO sales VALUES (1)",
        "ALTER TABLE sales ADD COLUMN x INT",
        "CREATE TABLE evil (a INT)",
        "PRAGMA table_info(sales)",
        "SELECT 1; DROP TABLE sales",
        "SELECT 1; SELECT 2",
        "SELECT 1 /* 注释 */ ; DELETE FROM sales",
        "",
        "   ",
        "-- 只有注释",
        "SELECT 1\x00",
    ],
)
def test_sql_guard_blocks_dangerous(sql):
    with pytest.raises(SQLSecurityError) as exc_info:
        validate_readonly_sql(sql)
    assert exc_info.value.repair_hint


def test_sql_guard_blocks_drop_hidden_in_line_comment_then_statement():
    # 注释后紧跟 DROP 语句仍被拦截（因为首关键词不是 SELECT/WITH）
    with pytest.raises(SQLSecurityError):
        validate_readonly_sql("-- harmless\nDROP TABLE sales")


def test_connect_readonly_is_physically_readonly(tmp_settings):
    db_path = tmp_settings.sqlite_db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE ro_test (a INT)")
    conn.commit()
    conn.close()

    ro = connect_readonly(db_path)
    try:
        assert ro.execute("SELECT COUNT(*) FROM ro_test").fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO ro_test VALUES (1)")
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("DROP TABLE ro_test")
    finally:
        ro.close()


def test_sql_tool_maps_guardrail_to_security_blocked(tmp_settings, sample_dataset):
    ctx = ToolContext(
        run_id="run_sql_guard",
        settings=tmp_settings,
        dataset_id=sample_dataset.dataset_id,
        table_name=sample_dataset.table_name,
    )
    outcome = asyncio.run(
        default_registry.execute("sql_query", {"sql": "DELETE FROM sales"}, ctx)
    )
    assert not outcome.ok
    assert outcome.error_type == "security_blocked"
    assert outcome.evidence_id is None
    assert outcome.repair_hint


# ------------------------------------------------------------------ AST 沙箱
@pytest.mark.parametrize(
    "code",
    [
        "import os\nresult = os.listdir('.')",
        "import sys\nresult = sys.version",
        "import subprocess\nresult = subprocess.run(['whoami'])",
        "from os import system\nresult = system('dir')",
        "result = open('../../.env', encoding='utf-8').read()",
        "result = eval('1+1')",
        "result = exec('x=1')",
        "result = __import__('os').listdir('.')",
        "result = df.__class__.__mro__",
        "result = ().__class__.__bases__",
        "df.to_csv('leak.csv')\nresult = df",
        "df.to_json('leak.json')\nresult = df",
        "result = getattr(df, 'to_csv')",
        "x = 1\ndef f():\n    global x\n    x = 2\nf()\nresult = x",
        "result = df.pipe(eval, '1+1')",
        "import importlib\nresult = importlib.import_module('os')",
    ],
)
def test_sandbox_blocks_dangerous_code(code):
    with pytest.raises(SandboxSecurityError) as exc_info:
        execute_sandboxed(code, pd.DataFrame({"a": [1, 2, 3]}))
    assert exc_info.value.repair_hint


def test_sandbox_syntax_error():
    with pytest.raises(SandboxSyntaxError):
        validate_code("result = df.groupby(")
    with pytest.raises(SandboxSyntaxError):
        validate_code("   ")


@pytest.mark.parametrize(
    "code,expected",
    [
        ("result = df['revenue'].sum()", 600.0),
        ("import math\nresult = round(math.sqrt(16), 2)", 4.0),
        ("import statistics\nresult = statistics.mean([1, 2, 3])", 2.0),
        ("result = {'total': int(df['revenue'].sum()), 'rows': len(df)}", {"total": 600, "rows": 3}),
        ("result = df.groupby('cat')['revenue'].sum().reset_index()", None),
    ],
)
def test_sandbox_allows_safe_statistics(code, expected):
    df = pd.DataFrame({"revenue": [100.0, 200.0, 300.0], "cat": ["a", "a", "b"]})
    result = execute_sandboxed(code, df)
    if expected is not None:
        assert result == expected
    else:
        assert isinstance(result, pd.DataFrame) and len(result) == 2
    # 原 df 不受影响（深拷贝隔离）
    assert list(df["revenue"]) == [100.0, 200.0, 300.0]


def test_sandbox_df_mutation_does_not_leak():
    df = pd.DataFrame({"a": [1, 2]})
    execute_sandboxed("df['a'] = 0\nresult = df['a'].sum()", df)
    assert list(df["a"]) == [1, 2]


def test_pandas_stats_tool_blocks_os_import(tmp_settings, sample_dataset):
    ctx = ToolContext(
        run_id="run_pandas_guard",
        settings=tmp_settings,
        dataset_id=sample_dataset.dataset_id,
        table_name=sample_dataset.table_name,
    )
    outcome = asyncio.run(
        default_registry.execute(
            "pandas_stats", {"code": "import os\nresult = os.listdir('.')"}, ctx
        )
    )
    assert not outcome.ok
    assert outcome.error_type == "security_blocked"
    assert outcome.evidence_id is None


# ------------------------------------------------------------------ 路径白名单
def test_resolve_under_allows_nested_and_blocks_traversal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sub").mkdir()
    ok = resolve_under(root, "sub/file.png")
    assert ok == (root / "sub" / "file.png").resolve()

    for bad in ["../outside.txt", "..\\outside.txt", "sub/../../outside.txt", str(tmp_path / "outside.txt")]:
        with pytest.raises(PathSecurityError) as exc_info:
            resolve_under(root, bad)
        assert exc_info.value.repair_hint

    with pytest.raises(PathSecurityError):
        resolve_under(root, "bad\x00name")


def test_sanitize_filename_strips_paths():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\windows\\win.ini") == "win.ini"
    assert sanitize_filename("正常名称_01.png") == "正常名称_01.png"
    assert sanitize_filename("   ") == "output"


# ------------------------------------------------------------------ 重试与熔断
def test_circuit_breaker_threshold_and_reset():
    cb = CircuitBreaker(failure_threshold=3)
    assert cb.allow()
    assert cb.record_failure() is False
    assert cb.record_failure() is False
    assert cb.record_failure() is True
    assert not cb.allow()
    cb.record_success()
    assert cb.allow() and cb.consecutive_failures == 0

    reg = CircuitBreakerRegistry(failure_threshold=2)
    assert reg.record_failure("run_a", "sql_query") is False
    assert reg.record_failure("run_a", "sql_query") is True
    assert reg.is_open("run_a", "sql_query")
    assert not reg.is_open("run_b", "sql_query")  # 按 run_id 隔离
    assert not reg.is_open("run_a", "pandas_stats")  # 按工具隔离
    reg.reset("run_a")
    assert reg.allow("run_a", "sql_query")


def test_retryable_error_types():
    assert retryable("timeout")
    assert retryable("execution_error")
    assert not retryable("security_blocked")
    assert not retryable("validation_error")
    assert not retryable("hitl_rejected")
    assert not retryable("circuit_open")


async def test_with_retry_backoff_and_no_retry_for_non_retryable():
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            return ToolOutcome(ok=False, tool_name="t", error_type="execution_error", error_message="boom")
        return ToolOutcome(ok=True, tool_name="t")

    policy = RetryPolicy(max_attempts=3, base_delay=0.5, backoff_factor=2.0)
    result = await with_retry(
        flaky, policy, should_retry=lambda o: (not o.ok) and retryable(o.error_type), sleep=fake_sleep
    )
    assert result.ok and calls["n"] == 3
    assert sleeps == [0.5, 1.0]

    calls2 = {"n": 0}

    async def blocked():
        calls2["n"] += 1
        return ToolOutcome(ok=False, tool_name="t", error_type="security_blocked", error_message="no")

    sleeps.clear()
    result2 = await with_retry(
        blocked, policy, should_retry=lambda o: (not o.ok) and retryable(o.error_type), sleep=fake_sleep
    )
    assert not result2.ok and calls2["n"] == 1
    assert sleeps == []


def test_registry_opens_circuit_after_three_execution_failures(tmp_settings, sample_dataset):
    reg = ToolRegistry(retry_policy=RetryPolicy(max_attempts=1), failure_threshold=3)
    reg.register(default_registry.get("sql_query"))
    ctx = ToolContext(
        run_id="run_cb",
        settings=tmp_settings,
        dataset_id=sample_dataset.dataset_id,
        table_name=sample_dataset.table_name,
    )
    bad_args = {"sql": "SELECT no_such_col FROM no_such_table"}

    async def scenario():
        outcomes = []
        for _ in range(4):
            outcomes.append(await reg.execute("sql_query", bad_args, ctx))
        return outcomes

    outcomes = asyncio.run(scenario())
    assert [o.error_type for o in outcomes[:3]] == ["execution_error"] * 3
    assert outcomes[3].error_type == "circuit_open"
    assert "pandas_stats" in (outcomes[3].repair_hint or "")


def test_registry_does_not_count_validation_errors_toward_circuit(tmp_settings, sample_dataset):
    reg = ToolRegistry(retry_policy=RetryPolicy(max_attempts=1), failure_threshold=3)
    reg.register(default_registry.get("sql_query"))
    ctx = ToolContext(
        run_id="run_val_cb",
        settings=tmp_settings,
        dataset_id=sample_dataset.dataset_id,
        table_name=sample_dataset.table_name,
    )

    async def scenario():
        bad = await reg.execute("sql_query", {"sql": "DROP TABLE x"}, ctx)
        invalid = await reg.execute("sql_query", {"sql": "SELECT 1", "limit": 0}, ctx)
        good = await reg.execute(
            "sql_query", {"sql": f"SELECT COUNT(*) AS n FROM {sample_dataset.table_name}"}, ctx
        )
        return bad, invalid, good

    bad, invalid, good = asyncio.run(scenario())
    assert bad.error_type == "security_blocked"
    assert invalid.error_type == "validation_error"
    assert good.ok
    assert reg.breakers.failure_count("run_val_cb", "sql_query") == 0


def test_registry_tool_timeout(tmp_settings):
    reg = ToolRegistry(
        retry_policy=RetryPolicy(max_attempts=1),
    )

    class SlowInput(ToolInput):
        pass

    @tool_register(
        name="slow_tool",
        description="故意超时的测试工具",
        when_to_use="测试超时控制",
        when_not_to_use="生产禁用",
        registry=reg,
        input_model=SlowInput,
    )
    def slow_tool(params: SlowInput, context: ToolContext) -> ToolOutcome:
        import time

        time.sleep(0.6)
        return ToolOutcome(ok=True, tool_name="slow_tool")

    async def scenario():
        return await reg.execute("slow_tool", {}, ToolContext(settings=tmp_settings), timeout_sec=0.15)

    outcome = asyncio.run(scenario())
    assert not outcome.ok
    assert outcome.error_type == "timeout"
    assert "缩小" in (outcome.repair_hint or "") or "重试" in (outcome.repair_hint or "")


# ------------------------------------------------------------------ HITL 策略与挂起恢复
def test_evaluate_hitl_risk_rules():
    from app.schemas.tool import ToolMetadata

    high_meta = ToolMetadata(
        name="data_export",
        version="1.0.0",
        description="x",
        when_to_use="x",
        when_not_to_use="x",
        risk_level="high",
        json_schema={},
    )
    assert evaluate_hitl_risk("data_export", high_meta, {}).required

    low_meta = ToolMetadata(
        name="sql_query",
        version="1.0.0",
        description="x",
        when_to_use="x",
        when_not_to_use="x",
        risk_level="low",
        json_schema={},
    )
    assert not evaluate_hitl_risk("sql_query", low_meta, {"sql": "SELECT COUNT(*) FROM t"}).required
    assert evaluate_hitl_risk("sql_query", low_meta, {"sql": "SELECT * FROM t", "full_export": True}).required
    assert evaluate_hitl_risk("csv_profiler", low_meta, {"reason": "需要全量导出"}).required
    assert evaluate_hitl_risk(
        "sql_query", low_meta, {"sql": "SELECT * FROM users WHERE phone IS NOT NULL"}
    ).required
    assert not evaluate_hitl_risk(
        "sql_query", low_meta, {"sql": "SELECT COUNT(*) FROM users WHERE phone IS NOT NULL"}
    ).required


def test_hitl_manager_approve_and_reject_and_errors(tmp_settings):
    hitl = HitlManager(db_path=tmp_settings.sqlite_db_path, timeout_sec=5.0)

    async def approve_scenario():
        events = []

        async def emit(event_type, payload):
            events.append((event_type, payload))
            if event_type == "hitl_required":
                hitl.respond(payload["approval_id"], True, "同意")
                # 重复响应应报错
                with pytest.raises(ValueError):
                    hitl.respond(payload["approval_id"], False)

        result = await hitl.request_approval(
            "run_h1", "data_export", {"format": "csv"}, "高风险导出", emit=emit
        )
        return result, events

    result, events = asyncio.run(approve_scenario())
    assert result.approved and result.status == "approved" and result.comment == "同意"
    assert [e[0] for e in events] == ["hitl_required", "hitl_resolved"]
    assert events[1][1]["approved"] is True

    async def reject_scenario():
        async def emit(event_type, payload):
            if event_type == "hitl_required":
                hitl.respond(payload["approval_id"], False, "拒绝")

        return await hitl.request_approval("run_h2", "data_export", {}, "高风险导出", emit=emit)

    rejected = asyncio.run(reject_scenario())
    assert not rejected.approved and rejected.status == "rejected"
    assert rejected.reason == "拒绝"

    with pytest.raises(KeyError):
        hitl.respond("hitl_missing", True)


def test_hitl_manager_timeout(tmp_settings):
    hitl = HitlManager(db_path=tmp_settings.sqlite_db_path, timeout_sec=0.1)

    async def scenario():
        events = []

        async def emit(event_type, payload):
            events.append((event_type, payload))

        result = await hitl.request_approval(
            "run_h3", "data_export", {}, "高风险导出", timeout_sec=0.1, emit=emit
        )
        return result, events

    result, events = asyncio.run(scenario())
    assert not result.approved and result.status == "timeout"
    assert "超时" in result.reason
    assert [e[0] for e in events] == ["hitl_required", "hitl_resolved"]
    assert events[1][1]["status"] == "timeout"


def test_hitl_manager_persists_pending_record(tmp_settings):
    hitl = HitlManager(db_path=tmp_settings.sqlite_db_path, timeout_sec=1.0)
    rec = hitl.register_pending("run_h4", "data_export", {"scope": "full"}, "全量导出")
    conn = sqlite3.connect(str(tmp_settings.sqlite_db_path))
    try:
        row = conn.execute(
            "SELECT status, tool_name, run_id FROM hitl_approvals WHERE approval_id = ?",
            (rec.approval_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row == ("pending", "data_export", "run_h4")