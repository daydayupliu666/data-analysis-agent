"""data_export 扩展工具：高风险全量导出（risk_level="high"，命中 HITL 人工审批策略）。

用于演示“高风险操作挂起 -> SSE hitl_required -> 人工批准/拒绝后恢复”的完整闭环；
审批通过后仅在白名单目录 data/exports/ 下落盘，审批拒绝或超时则返回 hitl_rejected。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field

from app.guardrails.path_guard import resolve_under
from app.schemas.tool import ToolOutcome
from app.tools.common import json_safe
from app.tools.csv_profiler import get_dataset_info, load_table_dataframe
from app.tools.registry import BaseTool, ToolContext, ToolInput, default_registry


class DataExportInput(ToolInput):
    format: Literal["csv", "json"] = Field(default="csv", description="导出格式：csv 或 json")
    scope: Literal["full"] = Field(default="full", description="导出范围（目前仅支持 full 全量导出）")
    reason: str | None = Field(default=None, max_length=200, description="导出原因说明")


class DataExportTool(BaseTool):
    name = "data_export"
    version = "1.0.0"
    description = (
        "高风险扩展工具：将当前数据集全量明细导出为 CSV/JSON 文件（保存至 data/exports/）。"
        "标记为 risk_level=high，调用时必须经过 HITL 人工审批。"
    )
    when_to_use = (
        "仅当用户明确要求将整个数据集全量导出为文件、且愿意经过人工审批时使用。"
    )
    when_not_to_use = (
        "不要用于常规统计分析、汇总指标问答或绘图；不要未经用户要求主动导出明细数据。"
    )
    risk_level = "high"
    requires_hitl = True
    is_blocking = True
    timeout_sec = 20.0
    input_model = DataExportInput

    def run(self, params: DataExportInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        db_path = context.settings.sqlite_db_path
        table_name = context.table_name
        dataset_id = context.dataset_id
        if dataset_id:
            info = get_dataset_info(db_path, dataset_id)
            if info is not None:
                table_name = info.table_name
        if not table_name:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message="未绑定数据集：无法全量导出",
                repair_hint="请先上传 CSV 或加载示例数据集。",
            )
        try:
            df = load_table_dataframe(db_path, table_name)
        except Exception as exc:  # noqa: BLE001
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"加载数据集失败: {exc}",
                repair_hint="请确认数据集已成功入库。",
            )

        export_dir = resolve_under(context.settings.data_dir, "exports")
        export_dir.mkdir(parents=True, exist_ok=True)
        base = f"export_{dataset_id or 'dataset'}_{uuid4().hex[:8]}"
        target = resolve_under(export_dir, f"{base}.{params.format}")
        if params.format == "csv":
            df.to_csv(target, index=False, encoding="utf-8-sig")
        else:
            records = [
                {str(k): json_safe(v) for k, v in rec.items()}
                for rec in df.to_dict(orient="records")
            ]
            target.write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        data: dict[str, Any] = {
            "format": params.format,
            "scope": params.scope,
            "row_count": int(len(df)),
            "artifact_path": str(target),
            "filename": target.name,
            "reason": params.reason,
        }
        summary = (
            f"全量导出完成：{len(df)} 行数据已导出为 {params.format.upper()} 文件 {target.name}（经人工审批）"
        )
        return ToolOutcome(
            ok=True,
            tool_name=self.name,
            data=data,
            summary=summary,
            artifact_paths=[str(target)],
        )


data_export_tool = DataExportTool()
default_registry.register(data_export_tool)