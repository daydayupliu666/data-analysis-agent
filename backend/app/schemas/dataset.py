"""数据集上传与画像契约。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ColumnProfile(BaseModel):
    name: str
    dtype: str  # integer / float / string / datetime / boolean
    non_null_count: int
    null_count: int
    null_ratio: float
    unique_count: int
    min: Any = None
    max: Any = None
    mean: float | None = None
    sample_values: list[Any] = Field(default_factory=list)


class DatasetProfile(BaseModel):
    row_count: int
    col_count: int
    columns: list[ColumnProfile]
    missing_cells: int = 0
    missing_ratio: float = 0.0
    preview: list[dict[str, Any]] = Field(default_factory=list)
    encoding: str | None = None


class DatasetInfo(BaseModel):
    dataset_id: str
    filename: str
    table_name: str
    row_count: int
    col_count: int
    encoding: str | None = None
    profile: DatasetProfile
    created_at: str | None = None