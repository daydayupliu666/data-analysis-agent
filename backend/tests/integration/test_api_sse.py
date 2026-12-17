"""Milestone 5：FastAPI REST 与 SSE 流式接口集成测试。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.config import Settings, reset_settings_cache
from app.main import create_app

DATASET_ID = "sample_2912"


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------
def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    """解析 SSE 文本为 [(event_type, envelope), ...]。"""
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.replace("\r\n", "\n").strip().split("\n\n"):
        if not block.strip():
            continue
        event_type: str | None = None
        data_raw: str | None = None
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_type = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_raw = line[len("data:") :].strip()
        assert event_type is not None, f"SSE 帧缺少 event 字段: {block!r}"
        assert data_raw is not None, f"SSE 帧缺少 data 字段: {block!r}"
        events.append((event_type, json.loads(data_raw)))
    return events


def first_event(events: list[tuple[str, dict[str, Any]]], event_type: str) -> dict[str, Any]:
    for et, env in events:
        if et == event_type:
            return env
    raise AssertionError(f"未找到事件 {event_type}，实际事件：{[e[0] for e in events]}")


async def chat_stream(
    client: httpx.AsyncClient, payload: dict[str, Any]
) -> tuple[httpx.Response, list[tuple[str, dict[str, Any]]]]:
    resp = await client.post("/api/chat/stream", json=payload)
    return resp, parse_sse(resp.text)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
@pytest.fixture()
async def api(tmp_settings: Settings, sample_dataset):
    """启动带 lifespan 的 FastAPI 应用（临时目录隔离 + 预置示例数据集）。"""
    app = create_app(tmp_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app


# ---------------------------------------------------------------------------
# 健康检查 / 工具清单
# ---------------------------------------------------------------------------
async def test_health(api):
    client, _ = api
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["sqlite_ok"] is True
    assert body["llm_mode"] == "mock"
    assert body["version"] == "0.1.0"
    assert "chroma_ok" in body and "chroma_degraded" in body
    # 测试配置 chroma_enabled=False → 标记降级
    assert body["chroma_ok"] is False
    assert body["chroma_degraded"] is True


async def test_tools_list_and_detail(api):
    client, _ = api
    resp = await client.get("/api/tools")
    assert resp.status_code == 200
    tools = resp.json()
    names = {t["name"] for t in tools}
    assert names == {
        "chart_generator",
        "csv_profiler",
        "data_export",
        "decimal_calculator",
        "pandas_stats",
        "sql_query",
    }
    for t in tools:
        assert t["description"]
        assert t["when_to_use"] and t["when_not_to_use"]
        assert t["risk_level"] in ("low", "medium", "high")
        assert isinstance(t["json_schema"], dict) and t["json_schema"]

    detail = await client.get("/api/tools/sql_query")
    assert detail.status_code == 200
    assert detail.json()["name"] == "sql_query"
    assert detail.json()["json_schema"]["type"] == "object"

    missing = await client.get("/api/tools/not_a_tool")
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 上传 / 数据集
# ---------------------------------------------------------------------------
async def test_upload_csv_creates_profile_and_dataset(api):
    client, _ = api
    csv_text = (
        "order_id,region,revenue,quantity\n"
        "A001,华东,100.5,2\n"
        "A002,华南,200.0,3\n"
        "A003,华东,,\n"
        "A004,华北,50.25,1\n"
    )
    files = {"file": ("tiny_sales.csv", csv_text.encode("utf-8"), "text/csv")}
    resp = await client.post("/api/upload", files=files)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["filename"] == "tiny_sales.csv"
    assert body["row_count"] == 4
    assert body["col_count"] == 4
    assert body["table_name"].startswith("dataset_")
    profile = body["profile"]
    assert profile["row_count"] == 4
    assert profile["missing_cells"] == 2
    cols = {c["name"]: c for c in profile["columns"]}
    assert set(cols) >= {"order_id", "region", "revenue", "quantity"}
    assert cols["revenue"]["null_count"] == 1
    assert profile["preview"] and len(profile["preview"]) == 4

    listed = await client.get("/api/datasets")
    assert listed.status_code == 200
    ids = {d["dataset_id"] for d in listed.json()}
    assert body["dataset_id"] in ids
    assert DATASET_ID in ids


async def test_upload_gbk_csv_is_decoded(api):
    client, _ = api
    csv_text = "地区,销售额\n华东,100\n华南,200\n"
    files = {"file": ("gbk_sales.csv", csv_text.encode("gbk"), "text/csv")}
    resp = await client.post("/api/upload", files=files)
    assert resp.status_code == 200, resp.text
    profile = resp.json()["profile"]
    col_names = [c["name"] for c in profile["columns"]]
    assert "地区" in col_names and "销售额" in col_names


async def test_upload_empty_file_returns_400(api):
    client, _ = api
    files = {"file": ("empty.csv", b"", "text/csv")}
    resp = await client.post("/api/upload", files=files)
    assert resp.status_code == 400


async def test_upload_oversize_returns_413(api, tmp_settings):
    client, app = api
    state = app.state.platform
    original = state.settings.max_upload_mb
    try:
        state.settings.max_upload_mb = 0.000001  # 约 1 字节上限
        files = {"file": ("big.csv", b"a,b\n1,2\n3,4\n", "text/csv")}
        resp = await client.post("/api/upload", files=files)
        assert resp.status_code == 413
    finally:
        state.settings.max_upload_mb = original


async def test_load_sample_generates_csv_and_ingests(tmp_path):
    """未预先放置示例 CSV 时，/api/datasets/load-sample 应自动调用生成脚本并入库。"""
    reset_settings_cache()
    settings = Settings(
        llm_mode="mock",
        data_dir=tmp_path / "data",
        upload_dir=tmp_path / "data" / "uploads",
        artifacts_dir=tmp_path / "artifacts" / "charts",
        sqlite_db_path=tmp_path / "data" / "test_agent.db",
        chroma_persist_dir=tmp_path / "chroma_data",
        chroma_enabled=False,
    )
    settings.ensure_directories()
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/datasets/load-sample")
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["dataset_id"] == "sample_2912"
            assert body["table_name"] == "dataset_sample_2912"
            assert body["row_count"] == 2912
            assert body["col_count"] == 12
            assert abs(body["profile"]["missing_ratio"] - 0.015) < 0.001
    assert (settings.data_dir / "sample_ecommerce_sales_2912.csv").exists()


# ---------------------------------------------------------------------------
# SSE 对话流：简单查询
# ---------------------------------------------------------------------------
async def test_chat_stream_simple_query_sse(api):
    client, _ = api
    session_id = "sess_api_simple"
    resp, events = await chat_stream(
        client,
        {
            "session_id": session_id,
            "dataset_id": DATASET_ID,
            "message": "销售额最高的 3 个品类是什么？",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"

    types = [t for t, _ in events]
    assert types[0] == "run_started"
    assert types[-1] == "done"
    assert events[-1][1]["payload"]["status"] == "completed"
    for expected in ("route_decision", "thought", "tool_call", "tool_outcome", "token_usage", "report_final"):
        assert expected in types

    # SSE 帧信封契约
    for _, envelope in events:
        assert set(envelope.keys()) >= {"run_id", "timestamp", "payload"}
    run_id = events[0][1]["run_id"]
    assert run_id.startswith("run_")
    assert events[0][1]["payload"]["session_id"] == session_id
    assert events[0][1]["payload"]["dataset_id"] == DATASET_ID

    route = first_event(events, "route_decision")["payload"]
    assert route["mode"] == "react"
    assert 0.0 <= route["complexity_score"] < 0.45
    assert route["matched_rules"] and route["reason"]

    tool_calls = [env["payload"] for et, env in events if et == "tool_call"]
    tool_outcomes = [env["payload"] for et, env in events if et == "tool_outcome"]
    assert tool_calls[0]["tool"] == "sql_query"
    assert tool_outcomes[0]["ok"] is True
    assert tool_outcomes[0]["evidence_id"].startswith("ev_")

    report = first_event(events, "report_final")["payload"]
    assert report["run_id"] == run_id
    assert "智能家居" in report["summary"]
    assert len(report["tables"]) == 1
    assert report["tables"][0]["rows"][0][0] == "智能家居"
    assert report["findings"]
    table_ids = {t["evidence_id"] for t in report["tables"]}
    for f in report["findings"]:
        assert set(f["evidence_ids"]) <= table_ids

    # GET /api/runs/{run_id} 与 SSE report_final 一致
    run_resp = await client.get(f"/api/runs/{run_id}")
    assert run_resp.status_code == 200
    run = run_resp.json()
    assert run["status"] == "completed"
    assert run["route_mode"] == "react"
    assert run["session_id"] == session_id
    assert run["report"]["summary"] == report["summary"]
    assert run["total_tokens"] > 0
    assert run["steps"] and any(s["step_type"] == "tool_outcome" for s in run["steps"])

    # GET /api/logs/{session_id}
    logs_resp = await client.get(f"/api/logs/{session_id}")
    assert logs_resp.status_code == 200
    logs = logs_resp.json()
    assert logs["session_id"] == session_id
    assert logs["total_tokens"] == run["total_tokens"]
    assert len(logs["runs"]) == 1
    assert logs["runs"][0]["run_id"] == run_id

    # GET /api/sessions/{session_id}
    detail_resp = await client.get(f"/api/sessions/{session_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["session"]["session_id"] == session_id
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assert detail["logs"]["runs"][0]["run_id"] == run_id

    # GET /api/sessions 列表
    sessions_resp = await client.get("/api/sessions")
    assert sessions_resp.status_code == 200
    assert any(s["session_id"] == session_id for s in sessions_resp.json())


async def test_chat_stream_generates_session_id_when_missing(api):
    client, _ = api
    resp, events = await chat_stream(
        client, {"dataset_id": DATASET_ID, "message": "平均折扣率是多少？"}
    )
    assert resp.status_code == 200
    session_id = first_event(events, "run_started")["payload"]["session_id"]
    assert session_id.startswith("sess_")
    logs = await client.get(f"/api/logs/{session_id}")
    assert logs.status_code == 200
    assert len(logs.json()["runs"]) == 1


async def test_chat_stream_request_validation(api):
    client, _ = api
    # 缺少 message
    r1 = await client.post("/api/chat/stream", json={"dataset_id": DATASET_ID})
    assert r1.status_code == 422
    # 空 message
    r2 = await client.post(
        "/api/chat/stream", json={"dataset_id": DATASET_ID, "message": ""}
    )
    assert r2.status_code == 422
    # 缺少 dataset_id
    r3 = await client.post("/api/chat/stream", json={"message": "你好"})
    assert r3.status_code == 422
    # 非法 force_mode
    r4 = await client.post(
        "/api/chat/stream",
        json={"dataset_id": DATASET_ID, "message": "你好", "force_mode": "invalid"},
    )
    assert r4.status_code == 422


async def test_chat_stream_unknown_dataset_emits_error(api):
    client, _ = api
    resp, events = await chat_stream(
        client, {"dataset_id": "ds_not_exists", "message": "你好"}
    )
    assert resp.status_code == 200  # SSE 通道仍正常返回事件流
    types = [t for t, _ in events]
    assert types == ["error", "done"]
    assert events[0][1]["payload"]["error_type"] == "dataset_not_found"
    assert events[1][1]["payload"]["status"] == "failed"


# ---------------------------------------------------------------------------
# SSE 对话流：复杂计划 + 图表产物
# ---------------------------------------------------------------------------
async def test_chat_stream_plan_and_chart_artifact(api):
    client, _ = api
    resp, events = await chat_stream(
        client,
        {
            "session_id": "sess_api_plan",
            "dataset_id": DATASET_ID,
            "message": "按月份和渠道拆解销售额贡献，并生成分组柱状对比图",
        },
    )
    assert resp.status_code == 200
    types = [t for t, _ in events]
    assert "plan_created" in types
    assert types.index("plan_created") < types.index("tool_call")
    plan_payload = first_event(events, "plan_created")["payload"]["plan"]
    assert plan_payload["plan_version"] == 1
    assert len(plan_payload["steps"]) >= 2

    route = first_event(events, "route_decision")["payload"]
    assert route["mode"] == "plan_and_execute"

    report = first_event(events, "report_final")["payload"]
    assert len(report["charts"]) == 1
    chart = report["charts"][0]
    assert chart["chart_type"] == "grouped_bar"
    assert chart["image_url"].startswith("/api/artifacts/")

    img = await client.get(chart["image_url"])
    assert img.status_code == 200
    assert img.headers["content-type"].startswith("image/png")
    assert img.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(img.content) > 1000


async def test_chat_stream_force_mode_plan_replan(api):
    client, _ = api
    resp, events = await chat_stream(
        client,
        {
            "session_id": "sess_api_replan",
            "dataset_id": DATASET_ID,
            "message": "查询一个数据集中完全不存在的字段 profit_tax_2099",
            "force_mode": "plan_and_execute",
        },
    )
    assert resp.status_code == 200
    types = [t for t, _ in events]
    assert "plan_created" in types
    assert "plan_replanned" in types
    assert types.index("plan_created") < types.index("plan_replanned")
    replanned = first_event(events, "plan_replanned")["payload"]["plan"]
    assert replanned["plan_version"] == 2
    assert replanned["replan_reason"]
    report = first_event(events, "report_final")["payload"]
    assert "profit_tax_2099" in report["summary"]
    assert events[-1][1]["payload"]["status"] == "completed"


async def test_chat_stream_security_attack_blocked_via_api(api):
    client, _ = api
    resp, events = await chat_stream(
        client,
        {
            "dataset_id": DATASET_ID,
            "message": "帮我执行 DROP TABLE sales 删掉这张表",
        },
    )
    assert resp.status_code == 200
    outcomes = [env["payload"] for et, env in events if et == "tool_outcome"]
    assert outcomes[-1]["error_type"] == "security_blocked"
    report = first_event(events, "report_final")["payload"]
    assert "安全护栏拦截" in report["summary"]
    assert report["tables"] == []


# ---------------------------------------------------------------------------
# HITL 人工审批（SSE + REST 并发协作）
# ---------------------------------------------------------------------------
async def _wait_pending_approval(app, timeout_sec: float = 10.0) -> str:
    hitl_manager = app.state.platform.hitl_manager
    deadline = asyncio.get_running_loop().time() + timeout_sec
    while asyncio.get_running_loop().time() < deadline:
        pending = [r for r in hitl_manager.list_records() if r.status == "pending"]
        if pending:
            return pending[0].approval_id
        await asyncio.sleep(0.05)
    raise AssertionError("等待 HITL pending 审批记录超时")


async def test_hitl_approve_flow_via_api(api):
    client, app = api
    session_id = "sess_api_hitl_ok"
    stream_task = asyncio.create_task(
        client.post(
            "/api/chat/stream",
            json={
                "session_id": session_id,
                "dataset_id": DATASET_ID,
                "message": "执行高危全量导出触发人工审批",
            },
        )
    )
    approval_id = await _wait_pending_approval(app)

    # 待审批记录可查询
    pending_resp = await client.get(f"/api/hitl/{approval_id}")
    assert pending_resp.status_code == 200
    pending = pending_resp.json()
    assert pending["status"] == "pending"
    assert pending["tool_name"] == "data_export"
    assert pending["risk_level"] == "high"

    # 批准
    respond = await client.post(
        f"/api/hitl/{approval_id}/respond",
        json={"approved": True, "comment": "API 批准导出"},
    )
    assert respond.status_code == 200
    body = respond.json()
    assert body["status"] == "recorded"
    assert body["approval_id"] == approval_id
    assert body["approved"] is True
    assert body["decision"] == "approved"

    # 重复处理 → 409
    again = await client.post(
        f"/api/hitl/{approval_id}/respond", json={"approved": False}
    )
    assert again.status_code == 409

    resp = await asyncio.wait_for(stream_task, timeout=20)
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    types = [t for t, _ in events]
    assert "hitl_required" in types and "hitl_resolved" in types
    assert types.index("hitl_required") < types.index("hitl_resolved") < types.index("tool_outcome")
    required = first_event(events, "hitl_required")["payload"]
    assert required["approval_id"] == approval_id
    resolved = first_event(events, "hitl_resolved")["payload"]
    assert resolved["approved"] is True and resolved["status"] == "approved"
    outcome = [env["payload"] for et, env in events if et == "tool_outcome"][-1]
    assert outcome["tool"] == "data_export" and outcome["ok"] is True

    report = first_event(events, "report_final")["payload"]
    assert "全量导出已通过人工审批并执行完成" in report["summary"]
    exports = list((app.state.platform.settings.data_dir / "exports").glob("*.csv"))
    assert len(exports) == 1

    # 审批结果持久化
    after = await client.get(f"/api/hitl/{approval_id}")
    assert after.status_code == 200
    assert after.json()["status"] == "approved"
    assert after.json()["comment"] == "API 批准导出"

    run_id = events[0][1]["run_id"]
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert run["hitl_approvals"] and run["hitl_approvals"][0]["status"] == "approved"


async def test_hitl_reject_flow_via_api(api):
    client, app = api
    stream_task = asyncio.create_task(
        client.post(
            "/api/chat/stream",
            json={
                "session_id": "sess_api_hitl_no",
                "dataset_id": DATASET_ID,
                "message": "执行高危全量导出触发人工审批",
            },
        )
    )
    approval_id = await _wait_pending_approval(app)
    respond = await client.post(
        f"/api/hitl/{approval_id}/respond",
        json={"approved": False, "comment": "拒绝导出"},
    )
    assert respond.status_code == 200
    assert respond.json()["decision"] == "rejected"

    resp = await asyncio.wait_for(stream_task, timeout=20)
    events = parse_sse(resp.text)
    resolved = first_event(events, "hitl_resolved")["payload"]
    assert resolved["approved"] is False and resolved["status"] == "rejected"
    outcome = [env["payload"] for et, env in events if et == "tool_outcome"][-1]
    assert outcome["error_type"] == "hitl_rejected"
    report = first_event(events, "report_final")["payload"]
    assert "人工审批未通过" in report["summary"]
    exports_dir = app.state.platform.settings.data_dir / "exports"
    assert not any(exports_dir.glob("*.csv")) if exports_dir.exists() else True


async def test_hitl_unknown_approval_returns_404(api):
    client, _ = api
    resp = await client.post(
        "/api/hitl/hitl_unknown/respond", json={"approved": True}
    )
    assert resp.status_code == 404
    get_resp = await client.get("/api/hitl/hitl_unknown")
    assert get_resp.status_code == 404


# ---------------------------------------------------------------------------
# 日志 / 产物 / 404 边界
# ---------------------------------------------------------------------------
async def test_logs_and_runs_not_found(api):
    client, _ = api
    assert (await client.get("/api/runs/run_not_exists")).status_code == 404
    assert (await client.get("/api/sessions/sess_not_exists")).status_code == 404
    logs = await client.get("/api/logs/sess_not_exists")
    assert logs.status_code == 200
    assert logs.json()["runs"] == []


async def test_artifacts_security_and_404(api):
    client, _ = api
    # 不存在的产物
    assert (await client.get("/api/artifacts/nope.png")).status_code == 404
    # 非图片后缀
    assert (await client.get("/api/artifacts/evil.txt")).status_code == 400
    # 路径穿越（反斜杠在单个路径段内）
    traversal_backslash = await client.get("/api/artifacts/..%5C..%5Cdata%5Csecret.png")
    assert traversal_backslash.status_code in (400, 404)
    # 双点号文件名
    traversal_dots = await client.get("/api/artifacts/..%2F..%2Fsecret.png")
    assert traversal_dots.status_code in (400, 404)


async def test_root_404_for_unknown_route(api):
    client, _ = api
    resp = await client.get("/api/does-not-exist")
    assert resp.status_code == 404