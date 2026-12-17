"""可溯源分析报告强契约（docs/02_ARCHITECTURE_AND_CONTRACTS.md §4.3）。

本地计算证据（tables / charts）由后端直接装配，LLM 仅负责 summary / findings / limitations，
且 findings 必须引用已存在的 evidence_id。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TableEvidence(BaseModel):
    evidence_id: str
    title: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    source_tool: str


class ChartEvidence(BaseModel):
    evidence_id: str
    title: str
    chart_type: str
    image_url: str
    description: str


class FindingItem(BaseModel):
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)


class AnalysisReport(BaseModel):
    run_id: str
    summary: str
    findings: list[FindingItem] = Field(default_factory=list)
    tables: list[TableEvidence] = Field(default_factory=list)
    charts: list[ChartEvidence] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)