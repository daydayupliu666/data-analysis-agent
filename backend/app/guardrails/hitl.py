"""HITL 人工审批机制（docs/02 §7.4）。

- 内存注册表维护 dict[approval_id, asyncio.Event] 及待审批记录；
- 命中高风险工具/策略时：写入 SQLite hitl_approvals (pending) -> SSE 推送 hitl_required -> await 事件；
- 前端调用 POST /api/hitl/{approval_id}/respond 唤醒协程继续执行或返回 hitl_rejected。
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from uuid import uuid4

from app.schemas.tool import ToolMetadata

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]

_SENSITIVE_COLUMN_RE = re.compile(
    r"\b(phone|mobile|id_card|idcard|email|address|bank_card|card_no|password|secret)\b|手机号|身份证|银行卡|住址|密码",
    re.IGNORECASE,
)
_AGGREGATE_RE = re.compile(
    r"\b(count|sum|avg|min|max|group\s+by|distinct)\b", re.IGNORECASE
)
_SELECT_STAR_RE = re.compile(r"select\s+\*", re.IGNORECASE)
_EXPORT_FLAGS = ("full_export", "bulk_export", "export_all", "export_full", "require_approval")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class HitlDecision:
    required: bool
    reason: str = ""
    risk_level: str = "low"


@dataclass
class HitlResult:
    approval_id: str
    approved: bool
    status: Literal["approved", "rejected", "timeout"]
    comment: str | None = None
    reason: str = ""


@dataclass
class HitlRecord:
    approval_id: str
    run_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    risk_level: str = "high"
    status: str = "pending"
    comment: str | None = None
    created_at: str = ""
    resolved_at: str | None = None


def evaluate_hitl_risk(
    tool_name: str,
    metadata: ToolMetadata | None,
    arguments: dict[str, Any],
) -> HitlDecision:
    """风险策略：高风险工具 / 大范围导出 / 敏感字段全量明细提取 需人工审批。"""
    arg_text = json.dumps(arguments, ensure_ascii=False, default=str)

    if metadata is not None and metadata.risk_level == "high":
        return HitlDecision(
            required=True,
            reason=f"工具 {tool_name} 的风险等级为 high，需要人工确认后执行",
            risk_level="high",
        )

    for flag in _EXPORT_FLAGS:
        if arguments.get(flag) is True:
            return HitlDecision(
                required=True,
                reason="检测到大规模数据导出请求，需要人工审批",
                risk_level="high",
            )

    lowered = arg_text.lower()
    if any(k in lowered for k in ("全量导出", "批量导出", "export_all", "full_export", "bulk_export")):
        return HitlDecision(
            required=True,
            reason="检测到大规模数据导出策略命中（全量/批量导出），需要人工审批",
            risk_level="high",
        )

    sql_or_code = str(arguments.get("sql") or arguments.get("code") or "")
    if sql_or_code and _SENSITIVE_COLUMN_RE.search(sql_or_code):
        is_full_detail = bool(_SELECT_STAR_RE.search(sql_or_code)) and not _AGGREGATE_RE.search(sql_or_code)
        if is_full_detail:
            return HitlDecision(
                required=True,
                reason="检测到敏感字段全量明细提取请求，需要人工审批",
                risk_level="high",
            )

    return HitlDecision(required=False)


class HitlManager:
    """异步审批挂起/恢复管理器（内存事件 + SQLite 持久化）。"""

    def __init__(self, db_path: Path | str | None = None, timeout_sec: float = 180.0) -> None:
        self.db_path: Path | None = Path(db_path) if db_path else None
        self.timeout_sec = timeout_sec
        self._events: dict[str, asyncio.Event] = {}
        self._records: dict[str, HitlRecord] = {}

    # ---- 持久化辅助 ----
    def _persist_pending(self, rec: HitlRecord) -> None:
        if not self.db_path:
            return
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=15.0)
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO hitl_approvals
                    (approval_id, run_id, tool_name, arguments_json, reason, status, comment, created_at, resolved_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rec.approval_id,
                        rec.run_id,
                        rec.tool_name,
                        json.dumps(rec.arguments, ensure_ascii=False, default=str),
                        rec.reason,
                        rec.status,
                        rec.comment,
                        rec.created_at,
                        rec.resolved_at,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    def _persist_resolved(self, rec: HitlRecord) -> None:
        if not self.db_path:
            return
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=15.0)
            try:
                conn.execute(
                    "UPDATE hitl_approvals SET status = ?, comment = ?, resolved_at = ? WHERE approval_id = ?",
                    (rec.status, rec.comment, rec.resolved_at, rec.approval_id),
                )
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    def register_pending(
        self,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str,
        approval_id: str | None = None,
        risk_level: str = "high",
    ) -> HitlRecord:
        """同步登记一条待审批记录并创建挂起事件（供 request_approval 与测试复用）。"""
        approval_id = approval_id or f"hitl_{uuid4().hex[:12]}"
        rec = HitlRecord(
            approval_id=approval_id,
            run_id=run_id,
            tool_name=tool_name,
            arguments=dict(arguments or {}),
            reason=reason,
            risk_level=risk_level,
            status="pending",
            created_at=utc_now_iso(),
        )
        self._records[approval_id] = rec
        self._events[approval_id] = asyncio.Event()
        self._persist_pending(rec)
        return rec

    async def request_approval(
        self,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str,
        *,
        timeout_sec: float | None = None,
        emit: EmitFn | None = None,
        risk_level: str = "high",
    ) -> HitlResult:
        """挂起等待审批：SSE 推送 hitl_required，等待 respond() 或超时。"""
        timeout = self.timeout_sec if timeout_sec is None else timeout_sec
        rec = self.register_pending(run_id, tool_name, arguments, reason, risk_level=risk_level)
        event = self._events[rec.approval_id]

        if emit is not None:
            await emit(
                "hitl_required",
                {
                    "approval_id": rec.approval_id,
                    "run_id": run_id,
                    "tool_name": tool_name,
                    "arguments": rec.arguments,
                    "reason": rec.reason,
                    "risk_level": rec.risk_level,
                    "timeout_sec": timeout,
                    "created_at": rec.created_at,
                },
            )

        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            rec.status = "timeout"
            rec.comment = "审批超时，已安全中止"
            rec.resolved_at = utc_now_iso()
            self._persist_resolved(rec)
            self._events.pop(rec.approval_id, None)
            if emit is not None:
                await emit(
                    "hitl_resolved",
                    {
                        "approval_id": rec.approval_id,
                        "approved": False,
                        "status": "timeout",
                        "comment": rec.comment,
                    },
                )
            return HitlResult(
                approval_id=rec.approval_id,
                approved=False,
                status="timeout",
                comment=rec.comment,
                reason=f"人工审批超时（{timeout:.0f}s），操作已中止",
            )

        self._events.pop(rec.approval_id, None)
        if emit is not None:
            await emit(
                "hitl_resolved",
                {
                    "approval_id": rec.approval_id,
                    "approved": rec.status == "approved",
                    "status": rec.status,
                    "comment": rec.comment,
                },
            )
        approved = rec.status == "approved"
        return HitlResult(
            approval_id=rec.approval_id,
            approved=approved,
            status="approved" if approved else "rejected",
            comment=rec.comment,
            reason="" if approved else (rec.comment or "用户拒绝了该操作"),
        )

    def respond(self, approval_id: str, approved: bool, comment: str | None = None) -> HitlRecord:
        """提交审批结果并唤醒挂起协程。

        Raises:
            KeyError: approval_id 不存在（包括已结束并被清理的记录）
            ValueError: 记录已处理
        """
        rec = self._records.get(approval_id)
        if rec is None:
            raise KeyError(approval_id)
        if rec.status != "pending":
            raise ValueError(f"审批记录状态为 {rec.status}，无法重复处理")
        rec.status = "approved" if approved else "rejected"
        rec.comment = comment
        rec.resolved_at = utc_now_iso()
        self._persist_resolved(rec)
        event = self._events.get(approval_id)
        if event is not None:
            event.set()
        return rec

    def get_record(self, approval_id: str) -> HitlRecord | None:
        return self._records.get(approval_id)

    def list_records(self, run_id: str | None = None) -> list[HitlRecord]:
        records = list(self._records.values())
        if run_id is not None:
            records = [r for r in records if r.run_id == run_id]
        return records

    def reset(self) -> None:
        self._events.clear()
        self._records.clear()


# 进程级默认审批管理器（API 与 Registry 共享；测试可注入独立实例）
default_hitl_manager: HitlManager = HitlManager()