"""Repository 持久化仓储层：统一管理数据集、会话、消息、运行轨迹、Token 统计、长期记忆与 HITL 审批。"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.schemas.api import (
    HitlApprovalOut,
    MessageOut,
    RunDetail,
    RunStepOut,
    SessionInfo,
    SessionLogsResponse,
)
from app.schemas.report import AnalysisReport
from app.storage.database import get_connection, init_db

# 估算成本单价（人民币 元 / 1K tokens，按 Qwen-Max 公开价格量级估算，仅用于展示）
INPUT_PRICE_PER_1K_CNY = 0.02
OUTPUT_PRICE_PER_1K_CNY = 0.06


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def estimate_cost_cny(prompt_tokens: int, completion_tokens: int) -> float:
    cost = (prompt_tokens / 1000.0) * INPUT_PRICE_PER_1K_CNY + (
        completion_tokens / 1000.0
    ) * OUTPUT_PRICE_PER_1K_CNY
    return round(cost, 6)


def estimate_tokens(text: str) -> int:
    """粗略估算中英文混合文本的 Token 数（中文按 ~1.5 字/token，英文按 ~4 字符/token）。"""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = len(text) - cjk
    return max(1, int(cjk / 1.5 + other / 4) + 1)


def _loads(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class Repository:
    """SQLite 数据访问层：所有写操作绑定 session_id / run_id。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_db(self.db_path)

    # ------------------------------------------------------------------ 内部
    def _conn(self) -> sqlite3.Connection:
        return get_connection(self.db_path)

    def ping(self) -> bool:
        try:
            conn = self._conn()
            try:
                conn.execute("SELECT 1").fetchone()
                return True
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    # ------------------------------------------------------------------ datasets
    def save_dataset(
        self,
        *,
        dataset_id: str,
        filename: str,
        table_name: str,
        file_path: str | Path,
        row_count: int,
        col_count: int,
        profile: Any,
        created_at: str | None = None,
    ) -> None:
        profile_json = (
            profile.model_dump_json() if hasattr(profile, "model_dump_json") else _dumps(profile)
        )
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO datasets
                (dataset_id, filename, table_name, file_path, row_count, col_count, profile_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    dataset_id,
                    filename,
                    table_name,
                    str(file_path),
                    row_count,
                    col_count,
                    profile_json,
                    created_at or utc_now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_dataset(self, dataset_id: str):
        from app.tools.csv_profiler import get_dataset_info

        return get_dataset_info(self.db_path, dataset_id)

    def list_datasets(self) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT dataset_id, filename, table_name, file_path, row_count, col_count, created_at "
                "FROM datasets ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------------ sessions
    def _row_to_session(self, row: sqlite3.Row) -> SessionInfo:
        return SessionInfo(
            session_id=row["session_id"],
            dataset_id=row["dataset_id"],
            title=row["title"],
            summary_text=row["summary_text"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create_session(
        self, session_id: str | None = None, dataset_id: str | None = None, title: str | None = None
    ) -> SessionInfo:
        session_id = session_id or f"sess_{uuid4().hex[:12]}"
        now = utc_now_iso()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO sessions (session_id, dataset_id, title, summary_text, created_at, updated_at) "
                "VALUES (?, ?, ?, NULL, ?, ?)",
                (session_id, dataset_id, title, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            return self._row_to_session(row)
        finally:
            conn.close()

    def ensure_session(
        self, session_id: str, dataset_id: str | None = None, title: str | None = None
    ) -> SessionInfo:
        existing = self.get_session(session_id)
        if existing is None:
            return self.create_session(session_id, dataset_id, title)
        if dataset_id and existing.dataset_id != dataset_id:
            self.update_session(session_id, dataset_id=dataset_id)
            existing.dataset_id = dataset_id
        return existing

    def get_session(self, session_id: str) -> SessionInfo | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            return self._row_to_session(row) if row else None
        finally:
            conn.close()

    def list_sessions(self, limit: int = 50) -> list[SessionInfo]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_session(r) for r in rows]
        finally:
            conn.close()

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        summary_text: str | None = None,
        dataset_id: str | None = None,
    ) -> None:
        sets: list[str] = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        if title is not None:
            sets.append("title = ?")
            params.append(title)
        if summary_text is not None:
            sets.append("summary_text = ?")
            params.append(summary_text)
        if dataset_id is not None:
            sets.append("dataset_id = ?")
            params.append(dataset_id)
        params.append(session_id)
        conn = self._conn()
        try:
            conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE session_id = ?", params)
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ messages
    def _row_to_message(self, row: sqlite3.Row) -> MessageOut:
        return MessageOut(
            id=row["id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            role=row["role"],
            content=row["content"],
            token_estimate=row["token_estimate"],
            is_compressed=bool(row["is_compressed"]),
            created_at=row["created_at"],
        )

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        run_id: str | None = None,
        token_estimate: int | None = None,
        is_compressed: bool = False,
        created_at: str | None = None,
    ) -> MessageOut:
        tokens = token_estimate if token_estimate is not None else estimate_tokens(content)
        now = created_at or utc_now_iso()
        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO messages (session_id, run_id, role, content, token_estimate, is_compressed, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, run_id, role, content, tokens, int(is_compressed), now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._row_to_message(row)
        finally:
            conn.close()

    def get_messages(
        self, session_id: str, *, include_compressed: bool = True, limit: int | None = None
    ) -> list[MessageOut]:
        conn = self._conn()
        try:
            sql = "SELECT * FROM messages WHERE session_id = ?"
            params: list[Any] = [session_id]
            if not include_compressed:
                sql += " AND is_compressed = 0"
            sql += " ORDER BY id ASC"
            if limit is not None:
                sql = f"SELECT * FROM (SELECT * FROM ({sql}) ORDER BY id DESC LIMIT ?) ORDER BY id ASC"
                params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_message(r) for r in rows]
        finally:
            conn.close()

    def compress_messages(
        self, session_id: str, message_ids: list[int], summary_text: str
    ) -> int:
        """将指定旧消息标记为已压缩并更新 session.summary_text；返回被压缩消息的 token 总数。"""
        if not message_ids:
            return 0
        conn = self._conn()
        try:
            placeholders = ",".join("?" for _ in message_ids)
            rows = conn.execute(
                f"SELECT COALESCE(SUM(token_estimate), 0) AS total FROM messages "
                f"WHERE session_id = ? AND id IN ({placeholders}) AND is_compressed = 0",
                [session_id, *message_ids],
            ).fetchone()
            tokens_saved = int(rows["total"] or 0)
            conn.execute(
                f"UPDATE messages SET is_compressed = 1 WHERE session_id = ? AND id IN ({placeholders})",
                [session_id, *message_ids],
            )
            conn.execute(
                "UPDATE sessions SET summary_text = ?, updated_at = ? WHERE session_id = ?",
                (summary_text, utc_now_iso(), session_id),
            )
            conn.commit()
            return tokens_saved
        finally:
            conn.close()

    # ------------------------------------------------------------------ runs
    def create_run(
        self,
        run_id: str,
        session_id: str,
        dataset_id: str | None,
        user_query: str,
        *,
        route_mode: str | None = None,
        route_reason: str | None = None,
        status: str = "running",
    ) -> None:
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO runs
                (run_id, session_id, dataset_id, user_query, route_mode, route_reason, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, session_id, dataset_id, user_query, route_mode, route_reason, status, utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def update_run(self, run_id: str, **fields: Any) -> None:
        allowed = {
            "route_mode",
            "route_reason",
            "status",
            "step_count",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "estimated_cost_cny",
            "duration_ms",
            "chroma_degraded",
            "report_json",
            "dataset_id",
        }
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "report_json" and value is not None and not isinstance(value, str):
                value = value.model_dump_json() if hasattr(value, "model_dump_json") else _dumps(value)
            if key == "chroma_degraded":
                value = int(bool(value))
            sets.append(f"{key} = ?")
            params.append(value)
        if not sets:
            return
        params.append(run_id)
        conn = self._conn()
        try:
            conn.execute(f"UPDATE runs SET {', '.join(sets)} WHERE run_id = ?", params)
            conn.commit()
        finally:
            conn.close()

    def add_step(
        self,
        run_id: str,
        step_index: int,
        step_type: str,
        *,
        tool_name: str | None = None,
        input: Any = None,
        output: Any = None,
        ok: bool = True,
        duration_ms: int = 0,
    ) -> RunStepOut:
        now = utc_now_iso()
        conn = self._conn()
        try:
            cur = conn.execute(
                """INSERT INTO run_steps
                (run_id, step_index, step_type, tool_name, input_json, output_json, ok, duration_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    step_index,
                    step_type,
                    tool_name,
                    _dumps(input) if input is not None else None,
                    _dumps(output) if output is not None else None,
                    int(ok),
                    duration_ms,
                    now,
                ),
            )
            conn.commit()
            return RunStepOut(
                id=cur.lastrowid,
                run_id=run_id,
                step_index=step_index,
                step_type=step_type,
                tool_name=tool_name,
                input=input,
                output=output,
                ok=ok,
                duration_ms=duration_ms,
                created_at=now,
            )
        finally:
            conn.close()

    def _row_to_step(self, row: sqlite3.Row) -> RunStepOut:
        return RunStepOut(
            id=row["id"],
            run_id=row["run_id"],
            step_index=row["step_index"],
            step_type=row["step_type"],
            tool_name=row["tool_name"],
            input=_loads(row["input_json"]),
            output=_loads(row["output_json"]),
            ok=bool(row["ok"]),
            duration_ms=row["duration_ms"],
            created_at=row["created_at"],
        )

    def get_steps(self, run_id: str) -> list[RunStepOut]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM run_steps WHERE run_id = ? ORDER BY id ASC", (run_id,)
            ).fetchall()
            return [self._row_to_step(r) for r in rows]
        finally:
            conn.close()

    def _row_to_run(self, row: sqlite3.Row, include_steps: bool = True) -> RunDetail:
        report = None
        raw_report = _loads(row["report_json"])
        if raw_report:
            try:
                report = AnalysisReport.model_validate(raw_report)
            except Exception:  # noqa: BLE001
                report = None
        steps = self.get_steps(row["run_id"]) if include_steps else []
        approvals = self.get_hitl_approvals(row["run_id"]) if include_steps else []
        return RunDetail(
            run_id=row["run_id"],
            session_id=row["session_id"],
            dataset_id=row["dataset_id"],
            user_query=row["user_query"],
            route_mode=row["route_mode"],
            route_reason=row["route_reason"],
            status=row["status"],
            step_count=row["step_count"],
            prompt_tokens=row["prompt_tokens"],
            completion_tokens=row["completion_tokens"],
            total_tokens=row["total_tokens"],
            estimated_cost_cny=row["estimated_cost_cny"],
            duration_ms=row["duration_ms"],
            chroma_degraded=bool(row["chroma_degraded"]),
            report=report,
            steps=steps,
            hitl_approvals=approvals,
            created_at=row["created_at"],
        )

    def get_run(self, run_id: str) -> RunDetail | None:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None
        finally:
            conn.close()

    def list_runs(self, session_id: str | None = None) -> list[RunDetail]:
        conn = self._conn()
        try:
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE session_id = ? ORDER BY created_at ASC", (session_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM runs ORDER BY created_at ASC").fetchall()
            return [self._row_to_run(r) for r in rows]
        finally:
            conn.close()

    def get_session_logs(self, session_id: str) -> SessionLogsResponse:
        runs = self.list_runs(session_id)
        total_tokens = sum(r.total_tokens for r in runs)
        total_cost = round(sum(r.estimated_cost_cny for r in runs), 6)
        return SessionLogsResponse(
            session_id=session_id,
            total_tokens=total_tokens,
            total_cost_cny=total_cost,
            runs=runs,
        )

    # ------------------------------------------------------------------ long-term memories
    def save_long_term_memory(
        self,
        *,
        memory_id: str | None = None,
        session_id: str | None,
        memory_type: str,
        content: str,
        keywords: list[str] | str = "",
        chroma_synced: bool = False,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        memory_id = memory_id or f"mem_{uuid4().hex[:12]}"
        keywords_text = ",".join(keywords) if isinstance(keywords, list) else (keywords or "")
        now = created_at or utc_now_iso()
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO long_term_memories
                (memory_id, session_id, memory_type, content, keywords, chroma_synced, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (memory_id, session_id, memory_type, content, keywords_text, int(chroma_synced), now),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "memory_id": memory_id,
            "session_id": session_id,
            "memory_type": memory_type,
            "content": content,
            "keywords": keywords_text,
            "chroma_synced": chroma_synced,
            "created_at": now,
        }

    def update_memory_chroma_synced(self, memory_id: str, synced: bool) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE long_term_memories SET chroma_synced = ? WHERE memory_id = ?",
                (int(synced), memory_id),
            )
            conn.commit()
        finally:
            conn.close()

    def list_long_term_memories(
        self, session_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM long_term_memories WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM long_term_memories ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def search_long_term_memories(self, query_keywords: list[str], top_k: int = 3) -> list[dict[str, Any]]:
        """SQLite 副本降级检索：关键词命中打分 + 时间倒序。"""
        rows = self.list_long_term_memories(limit=500)
        if not rows:
            return []
        scored: list[tuple[int, str, dict[str, Any]]] = []
        terms = [k.strip().lower() for k in query_keywords if k and k.strip()]
        for row in rows:
            haystack = f"{row.get('content', '')} {row.get('keywords', '')}".lower()
            score = 0
            if terms:
                for term in terms:
                    if term in haystack:
                        score += 1
            else:
                score = 1
            scored.append((score, row.get("created_at") or "", row))
        # 有命中分的优先；同分按时间倒序
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        positive = [item[2] for item in scored if item[0] > 0]
        if positive:
            return positive[:top_k]
        # 无关键词命中时按时间倒序返回最近的记忆
        ordered = sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)
        return ordered[:top_k]

    # ------------------------------------------------------------------ HITL approvals
    def save_hitl_approval(
        self,
        *,
        approval_id: str,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str,
        status: str = "pending",
        created_at: str | None = None,
    ) -> None:
        conn = self._conn()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO hitl_approvals
                (approval_id, run_id, tool_name, arguments_json, reason, status, comment, created_at, resolved_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL)""",
                (
                    approval_id,
                    run_id,
                    tool_name,
                    _dumps(arguments),
                    reason,
                    status,
                    created_at or utc_now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def update_hitl_approval(
        self, approval_id: str, *, status: str, comment: str | None = None, resolved_at: str | None = None
    ) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE hitl_approvals SET status = ?, comment = ?, resolved_at = ? WHERE approval_id = ?",
                (status, comment, resolved_at or utc_now_iso(), approval_id),
            )
            conn.commit()
        finally:
            conn.close()

    def get_hitl_approval(self, approval_id: str) -> HitlApprovalOut | None:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM hitl_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            return self._row_to_hitl(row) if row else None
        finally:
            conn.close()

    def _row_to_hitl(self, row: sqlite3.Row) -> HitlApprovalOut:
        return HitlApprovalOut(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            tool_name=row["tool_name"],
            arguments=_loads(row["arguments_json"]) or {},
            reason=row["reason"] or "",
            status=row["status"],
            comment=row["comment"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    def get_hitl_approvals(self, run_id: str | None = None) -> list[HitlApprovalOut]:
        conn = self._conn()
        try:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals WHERE run_id = ? ORDER BY created_at ASC", (run_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM hitl_approvals ORDER BY created_at DESC"
                ).fetchall()
            return [self._row_to_hitl(r) for r in rows]
        finally:
            conn.close()