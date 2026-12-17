"""Milestone 3：记忆层测试（Working / Short-term 摘要压缩 / Long-term Chroma + SQLite 降级）与 Repository。"""

from __future__ import annotations

import math

import pytest

from app.memory.long_term import HashingEmbeddingFunction, LongTermMemory, extract_keywords
from app.memory.short_term import ShortTermMemory
from app.memory.working import WorkingMemory
from app.schemas.agent import ExecutionPlan, PlanStep
from app.schemas.llm import LLMResponse, LLMUsage
from app.storage.repository import Repository, estimate_cost_cny, estimate_tokens


class FakeSummarizeLLM:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, *, task="chat", metadata=None, temperature=None):
        self.calls += 1
        assert task == "summarize"
        assert metadata and metadata["session_id"]
        return LLMResponse(
            content="摘要：用户先后询问了各区域销售额与渠道占比，重点关注华东区表现。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="fake"),
        )


# ------------------------------------------------------------------ Repository
def test_repository_persists_session_run_steps_and_logs(tmp_settings):
    repo = Repository(tmp_settings.sqlite_db_path)
    session = repo.ensure_session("sess_repo", dataset_id="ds_1", title="测试会话")
    assert session.session_id == "sess_repo"

    repo.add_message("sess_repo", "user", "销售额最高的品类？", run_id="run_1")
    repo.add_message("sess_repo", "assistant", "智能家居最高", run_id="run_1")
    msgs = repo.get_messages("sess_repo")
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].run_id == "run_1"
    assert msgs[0].token_estimate > 0

    repo.create_run("run_1", "sess_repo", "ds_1", "销售额最高的品类？", route_mode="react", route_reason="简单查询")
    repo.add_step("run_1", 1, "thought", output={"thought": "需要查询"})
    repo.add_step("run_1", 2, "tool_outcome", tool_name="sql_query", input={"sql": "SELECT 1"}, output={"ok": True}, ok=True, duration_ms=12)
    repo.update_run(
        "run_1",
        status="completed",
        step_count=2,
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        estimated_cost_cny=estimate_cost_cny(100, 50),
        duration_ms=1234,
        report_json={"run_id": "run_1", "summary": "ok", "findings": [], "tables": [], "charts": [], "limitations": []},
    )

    run = repo.get_run("run_1")
    assert run is not None
    assert run.status == "completed" and run.route_mode == "react"
    assert run.total_tokens == 150
    assert len(run.steps) == 2
    assert run.steps[1].tool_name == "sql_query"
    assert run.report is not None and run.report.summary == "ok"

    logs = repo.get_session_logs("sess_repo")
    assert logs.session_id == "sess_repo"
    assert logs.total_tokens == 150
    assert len(logs.runs) == 1
    assert logs.total_cost_cny == pytest.approx(estimate_cost_cny(100, 50))

    # 未注册字段被忽略（update_run 白名单）
    repo.update_run("run_1", unknown_field="x")
    assert repo.get_run("run_1") is not None


def test_token_and_cost_estimation():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") > 0
    assert estimate_tokens("销售额统计") > 0
    assert estimate_cost_cny(1000, 1000) == pytest.approx(0.08)


# ------------------------------------------------------------------ Working memory
def test_working_memory_tracks_evidence_and_plan():
    wm = WorkingMemory(run_id="run_wm", objective="分析", dataset_id="ds")
    wm.record_usage(10, 5)
    assert wm.total_tokens == 15
    assert wm.increment_step() == 1
    plan = ExecutionPlan(
        plan_version=1,
        objective="目标",
        steps=[PlanStep(step_id=1, title="步骤一", goal="聚合")],
    )
    wm.set_plan(plan)
    assert wm.plan is plan
    wm.add_evidence("ev_1", {"type": "table", "columns": ["a"], "rows": [[1]]})
    wm.add_evidence("ev_2", {"type": "chart", "image_url": "/api/artifacts/x.png"})
    assert wm.evidence_ids() == ["ev_1", "ev_2"]
    assert len(wm.table_evidences()) == 1 and len(wm.chart_evidences()) == 1
    wm.add_tool_call("sql_query", {"sql": "SELECT 1"}, ok=True, evidence_id="ev_1", summary="ok")
    wm.add_observation({"tool": "sql_query", "ok": True})
    assert "sql_query" in wm.summary_for_prompt()
    assert wm.get_evidence("ev_2")["image_url"].endswith(".png")


# ------------------------------------------------------------------ Short-term memory
def test_short_term_window_and_context(tmp_settings):
    repo = Repository(tmp_settings.sqlite_db_path)
    short = ShortTermMemory("sess_win", repo, window_size=3)
    for i in range(5):
        short.add_message("user", f"问题 {i}")
        short.add_message("assistant", f"回答 {i}")

    window = short.get_window_messages()
    assert len(window) == 6  # 3 轮 × 2 条
    assert window[0].content == "问题 2"
    assert window[-1].content == "回答 4"

    ctx = short.build_context_messages()
    assert len(ctx) == 6
    assert all(m["role"] in ("user", "assistant") for m in ctx)
    assert not short.needs_compression()


async def test_short_term_compression_with_llm(tmp_settings):
    repo = Repository(tmp_settings.sqlite_db_path)
    llm = FakeSummarizeLLM()
    short = ShortTermMemory(
        "sess_comp", repo, llm, window_size=6, token_threshold=40, keep_recent_rounds=2
    )
    long_text = "请分析各区域销售额与渠道占比情况并给出详细结论与建议" * 3
    for i in range(5):
        short.add_message("user", f"{long_text}（第{i}轮）")
        short.add_message("assistant", f"{long_text}——回答{i}")

    assert short.needs_compression()
    result = await short.maybe_compress()
    assert result is not None
    assert llm.calls == 1
    assert result.summary_text.startswith("摘要：")
    assert len(result.compressed_message_ids) > 0
    assert result.tokens_saved > 0
    assert result.usage.total_tokens == 30

    all_msgs = repo.get_messages("sess_comp")
    compressed = [m for m in all_msgs if m.is_compressed]
    assert len(compressed) == len(result.compressed_message_ids)
    # 仅保留最近 2 轮未压缩
    remaining = short.get_recent_messages(include_compressed=False)
    assert len(remaining) == 4

    ctx = short.build_context_messages()
    assert ctx[0]["role"] == "system" and "摘要" in ctx[0]["content"]
    assert len(ctx) == 5  # system 摘要 + 4 条近期消息

    # 未超阈值时不触发压缩
    short.token_threshold = 10**6
    assert await short.maybe_compress() is None
    assert llm.calls == 1


async def test_short_term_compression_fallback_without_llm(tmp_settings):
    repo = Repository(tmp_settings.sqlite_db_path)
    short = ShortTermMemory("sess_fb", repo, None, token_threshold=20, keep_recent_rounds=1)
    for i in range(6):
        short.add_message("user", f"用户问题内容很长很长 {i} " * 3)
        short.add_message("assistant", f"助手回答内容同样很长 {i} " * 3)
    result = await short.maybe_compress()
    assert result is not None
    assert result.usage.total_tokens == 0
    assert "用户历史问题" in result.summary_text
    assert short.get_summary() == result.summary_text


# ------------------------------------------------------------------ Long-term memory
def test_hashing_embedding_function_is_deterministic_and_normalized():
    ef = HashingEmbeddingFunction(dim=64)
    v1 = ef.embed_query("区域销售额对比")[0]
    v2 = ef(["区域销售额对比"])[0]
    assert v1 == v2
    assert len(v1) == 64
    assert math.isclose(math.sqrt(sum(x * x for x in v1)), 1.0, rel_tol=1e-6)
    assert ef.name() == "hashing-embedding-v1"
    assert extract_keywords("用户偏好：默认为中文报告")[:2]


def test_long_term_memory_chroma_primary_and_sqlite_copy(tmp_settings, tmp_path):
    repo = Repository(tmp_settings.sqlite_db_path)
    ltm = LongTermMemory(repo, tmp_path / "chroma_ok", chroma_enabled=True)
    assert ltm.chroma_ok and not ltm.chroma_degraded, ltm.last_error

    rec = ltm.save_memory("sess_lt", "用户偏好：所有金额保留两位小数并使用中文回答", "preference")
    assert rec["chroma_synced"] is True
    stored = repo.list_long_term_memories("sess_lt")
    assert len(stored) == 1 and stored[0]["chroma_synced"] == 1

    hits = ltm.retrieve_memories("金额 中文 小数", top_k=3)
    assert hits and hits[0]["source"] == "chroma"
    assert "保留两位小数" in hits[0]["content"]
    assert hits[0]["score"] is not None
    assert ltm.health()["chroma_ok"] is True


def test_long_term_memory_degrades_when_chroma_init_fails(tmp_settings, tmp_path):
    repo = Repository(tmp_settings.sqlite_db_path)

    class BrokenClient:
        def get_or_create_collection(self, **kwargs):
            raise RuntimeError("chroma unavailable")

    ltm = LongTermMemory(repo, tmp_path / "chroma_bad", client=BrokenClient())
    assert not ltm.chroma_ok
    assert ltm.chroma_degraded is True
    assert "chroma unavailable" in (ltm.last_error or "")

    rec = ltm.save_memory("sess_deg", "用户偏好：以后都用折线图展示趋势", "preference")
    assert rec["chroma_synced"] is False
    assert len(repo.list_long_term_memories("sess_deg")) == 1

    hits = ltm.retrieve_memories("折线图 趋势", top_k=3)
    assert hits and hits[0]["source"] == "sqlite_fallback"
    assert "折线图" in hits[0]["content"]
    assert ltm.chroma_degraded is True


def test_long_term_memory_degrades_when_chroma_query_fails(tmp_settings, tmp_path):
    repo = Repository(tmp_settings.sqlite_db_path)
    ltm = LongTermMemory(repo, tmp_path / "chroma_rt", chroma_enabled=True, client=_HealthyStubClient())
    ltm.save_memory("sess_rt", "用户偏好：导出时附带图表", "preference")

    class FailingQueryCollection:
        def count(self):
            return 1

        def query(self, **kwargs):
            raise RuntimeError("query boom")

    ltm._collection = FailingQueryCollection()  # type: ignore[assignment]
    hits = ltm.retrieve_memories("导出 图表", top_k=2)
    assert hits and hits[0]["source"] == "sqlite_fallback"
    assert ltm.chroma_degraded is True
    assert "query boom" in (ltm.last_error or "")


def test_long_term_memory_disabled_degrades_gracefully(tmp_settings, tmp_path):
    repo = Repository(tmp_settings.sqlite_db_path)
    ltm = LongTermMemory(repo, tmp_path / "chroma_off", chroma_enabled=False)
    assert not ltm.chroma_ok and ltm.chroma_degraded
    rec = ltm.save_memory("sess_off", "用户偏好：使用中文报告", "preference")
    assert rec["chroma_synced"] is False
    hits = ltm.retrieve_memories("中文 报告", top_k=2)
    assert hits and hits[0]["source"] == "sqlite_fallback"


class _HealthyStubClient:
    """内存假 Chroma 客户端：避免测试重复启动 PersistentClient 开销。"""

    def __init__(self) -> None:
        self._col = _StubCollection()

    def get_or_create_collection(self, name=None, embedding_function=None):
        assert embedding_function is not None
        return self._col


class _StubCollection:
    def __init__(self) -> None:
        self._items: dict[str, str] = {}

    def upsert(self, ids, documents, metadatas=None, **kwargs):
        for i, doc in zip(ids, documents):
            self._items[i] = doc

    def count(self) -> int:
        return len(self._items)

    def query(self, query_texts=None, n_results=1, **kwargs):
        docs = list(self._items.values())[:n_results]
        ids = list(self._items.keys())[:n_results]
        return {
            "ids": [ids],
            "documents": [docs],
            "metadatas": [[{} for _ in ids]],
            "distances": [[0.2 for _ in ids]],
        }