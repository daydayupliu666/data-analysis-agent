"""csv_profiler 工具：编码自动检测、数据画像、清洗列名并入库 SQLite。

既作为 Agent 可调用工具（读取已入库数据集的画像），也提供 API 上传/示例数据入库所需的辅助函数。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import chardet
import pandas as pd
from pydantic import Field

from app.config import Settings
from app.guardrails.path_guard import resolve_under, sanitize_filename
from app.schemas.dataset import ColumnProfile, DatasetInfo, DatasetProfile
from app.schemas.tool import ToolOutcome
from app.tools.common import json_safe, validate_table_name
from app.tools.registry import (
    BaseTool,
    ToolContext,
    ToolInput,
    default_registry,
)

# 常见 SQLite 关键字：清洗列名时若命中则加前缀避免 SQL 语法冲突
_SQL_KEYWORDS = {
    "select", "from", "where", "group", "order", "by", "table", "index", "insert",
    "update", "delete", "drop", "create", "alter", "join", "on", "as", "and", "or",
    "not", "null", "in", "like", "limit", "offset", "having", "union", "values",
    "set", "into", "default", "primary", "key", "check", "distinct", "between",
    "case", "when", "then", "else", "end", "is", "asc", "desc", "all", "any",
}
_DATE_HINT = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def detect_encoding(raw: bytes) -> str:
    """检测 CSV 字节流编码：优先 UTF-8-SIG / UTF-8，其次 GBK/GB18030，最后 chardet 兜底。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for candidate in ("utf-8", "gb18030", "gbk"):
        try:
            raw.decode(candidate)
            return candidate
        except (UnicodeDecodeError, LookupError):
            continue
    sample = raw[:65536]
    detected = chardet.detect(sample).get("encoding") or "utf-8"
    normalized = detected.lower()
    if normalized in ("gb2312", "gbk", "gb18030", "hz-gb-2312"):
        return "gb18030"
    if normalized in ("utf-8", "utf8", "ascii"):
        return "utf-8"
    return detected


def clean_column_names(columns: list[Any]) -> list[str]:
    """清洗列名为合法、唯一、小写的 SQLite 列名。"""
    cleaned: list[str] = []
    seen: dict[str, int] = {}
    for idx, raw in enumerate(columns):
        name = str(raw).strip()
        name = re.sub(r"[^\w]+", "_", name, flags=re.UNICODE).strip("_").lower()
        if not name:
            name = f"col_{idx + 1}"
        if name[0].isdigit():
            name = f"c_{name}"
        if name in _SQL_KEYWORDS:
            name = f"{name}_col"
        base = name
        if name in seen:
            seen[base] += 1
            name = f"{base}_{seen[base]}"
        else:
            seen[base] = 1
        cleaned.append(name)
    return cleaned


def _infer_series_dtype(series: pd.Series) -> tuple[str, pd.Series | None]:
    """返回 (推断类型, 解析后的 datetime Series 或 None)。"""
    if pd.api.types.is_bool_dtype(series):
        return "boolean", None
    if pd.api.types.is_integer_dtype(series):
        return "integer", None
    if pd.api.types.is_float_dtype(series):
        return "float", None
    if pd.api.types.is_datetime64_any_dtype(series):
        return "datetime", series
    non_null = series.dropna()
    if len(non_null) > 0:
        sample = non_null.head(200).astype(str)
        looks_like_date = sample.map(lambda s: bool(_DATE_HINT.match(s.strip()))).all()
        if looks_like_date:
            parsed = pd.to_datetime(non_null.astype(str), errors="coerce")
            if parsed.notna().all():
                parsed_full = pd.to_datetime(series.astype(str), errors="coerce")
                return "datetime", parsed_full
    return "string", None


def _profile_column(series: pd.Series, name: str, total_rows: int) -> ColumnProfile:
    non_null = int(series.notna().sum())
    null_count = int(series.isna().sum())
    null_ratio = round(null_count / total_rows, 6) if total_rows else 0.0
    dtype, dt_series = _infer_series_dtype(series)

    min_v: Any = None
    max_v: Any = None
    mean_v: float | None = None

    if dtype in ("integer", "float"):
        numeric = pd.to_numeric(series, errors="coerce")
        if numeric.notna().any():
            min_v = json_safe(numeric.min())
            max_v = json_safe(numeric.max())
            mean_v = round(float(numeric.mean()), 4)
    elif dtype == "datetime" and dt_series is not None:
        if dt_series.notna().any():
            min_v = dt_series.min().strftime("%Y-%m-%d")
            max_v = dt_series.max().strftime("%Y-%m-%d")
    elif dtype == "boolean":
        bool_series = series.dropna().astype(bool)
        if len(bool_series):
            min_v = bool(bool_series.min())
            max_v = bool(bool_series.max())

    sample_values: list[Any] = []
    for v in series.dropna().unique()[:5]:
        sample_values.append(json_safe(v))

    return ColumnProfile(
        name=name,
        dtype=dtype,
        non_null_count=non_null,
        null_count=null_count,
        null_ratio=null_ratio,
        unique_count=int(series.nunique(dropna=True)),
        min=min_v,
        max=max_v,
        mean=mean_v,
        sample_values=sample_values,
    )


def profile_dataframe(
    df: pd.DataFrame, *, encoding: str | None = None, preview_rows: int = 5
) -> DatasetProfile:
    """生成完整数据画像（行列数、字段类型、缺失值、数值基础统计、前 N 行预览）。"""
    row_count = int(len(df))
    col_count = int(len(df.columns))
    columns = [_profile_column(df[col], str(col), row_count) for col in df.columns]

    missing_cells = int(df.isna().sum().sum())
    total_cells = row_count * col_count
    missing_ratio = round(missing_cells / total_cells, 6) if total_cells else 0.0

    preview_df = df.head(preview_rows)
    preview = [
        {str(col): json_safe(val) for col, val in record.items()}
        for record in preview_df.to_dict(orient="records")
    ]

    return DatasetProfile(
        row_count=row_count,
        col_count=col_count,
        columns=columns,
        missing_cells=missing_cells,
        missing_ratio=missing_ratio,
        preview=preview,
        encoding=encoding,
    )


def load_table_dataframe(db_path: Path | str, table_name: str) -> pd.DataFrame:
    """从 SQLite 读取整张数据集表为 DataFrame。"""
    validate_table_name(table_name)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        return pd.read_sql_query(f'SELECT * FROM "{table_name}"', conn)
    finally:
        conn.close()


def save_dataset_record_with_path(db_path: Path | str, info: DatasetInfo, file_path: Path) -> None:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        conn.execute(
            """INSERT OR REPLACE INTO datasets
            (dataset_id, filename, table_name, file_path, row_count, col_count, profile_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                info.dataset_id,
                info.filename,
                info.table_name,
                str(file_path),
                info.row_count,
                info.col_count,
                info.profile.model_dump_json(),
                info.created_at or utc_now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_dataset_info(db_path: Path | str, dataset_id: str) -> DatasetInfo | None:
    """从 datasets 表读取数据集元数据与画像。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        table_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='datasets'"
        ).fetchone()
        if not table_exists:
            return None
        row = conn.execute(
            "SELECT dataset_id, filename, table_name, row_count, col_count, profile_json, created_at "
            "FROM datasets WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    profile_data = json.loads(row[5] or "{}")
    try:
        profile = DatasetProfile.model_validate(profile_data)
    except Exception:  # noqa: BLE001
        profile = DatasetProfile(row_count=row[3] or 0, col_count=row[4] or 0, columns=[])
    return DatasetInfo(
        dataset_id=row[0],
        filename=row[1],
        table_name=row[2],
        row_count=row[3],
        col_count=row[4],
        encoding=profile.encoding,
        profile=profile,
        created_at=row[6],
    )


def _table_name_for(dataset_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", dataset_id).lower().strip("_") or uuid4().hex[:8]
    if safe[0].isdigit():
        safe = f"ds_{safe}"
    return f"dataset_{safe}"


def _ingest_dataframe(
    df: pd.DataFrame,
    *,
    dataset_id: str,
    filename: str,
    encoding: str,
    file_path: Path,
    settings: Settings,
) -> DatasetInfo:
    df = df.copy()
    df.columns = clean_column_names(list(df.columns))
    table_name = validate_table_name(_table_name_for(dataset_id))
    profile = profile_dataframe(df, encoding=encoding)

    db_path = settings.sqlite_db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        need_init = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='datasets'"
        ).fetchone()
        if not need_init:
            from app.storage.database import init_db

            init_db(db_path)
        df.to_sql(table_name, conn, if_exists="replace", index=False)
        conn.commit()
    finally:
        conn.close()

    info = DatasetInfo(
        dataset_id=dataset_id,
        filename=filename,
        table_name=table_name,
        row_count=int(len(df)),
        col_count=int(len(df.columns)),
        encoding=encoding,
        profile=profile,
        created_at=utc_now_iso(),
    )
    save_dataset_record_with_path(db_path, info, file_path)
    return info


def ingest_csv_bytes(
    content: bytes,
    filename: str,
    settings: Settings,
    *,
    dataset_id: str | None = None,
) -> DatasetInfo:
    """上传 CSV 字节流 -> 编码检测 -> 保存到 UPLOAD_DIR -> 清洗列名 -> 画像 -> 入库 SQLite。"""
    if not content:
        raise ValueError("上传文件为空")
    original_name = Path(filename or "upload.csv").name
    if not original_name.lower().endswith(".csv"):
        raise ValueError("仅支持 .csv 格式文件")

    settings.ensure_directories()
    dataset_id = dataset_id or uuid4().hex[:12]
    safe_name = sanitize_filename(original_name, default="upload.csv")
    target = resolve_under(settings.upload_dir, f"{dataset_id}_{safe_name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    encoding = detect_encoding(content)
    try:
        df = pd.read_csv(target, encoding=encoding)
    except Exception:
        # 兜底：按 latin-1 读取避免直接报错
        encoding = "latin-1"
        df = pd.read_csv(target, encoding=encoding)

    return _ingest_dataframe(
        df,
        dataset_id=dataset_id,
        filename=original_name,
        encoding=encoding,
        file_path=target,
        settings=settings,
    )


def ingest_csv_file(
    csv_path: Path | str,
    settings: Settings,
    *,
    dataset_id: str,
    filename: str | None = None,
) -> DatasetInfo:
    """从本地 CSV 文件入库（内置 2,912 行示例数据集使用）。"""
    csv_path = Path(csv_path).resolve()
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV 文件不存在: {csv_path}")
    content = csv_path.read_bytes()
    encoding = detect_encoding(content)
    df = pd.read_csv(csv_path, encoding=encoding)
    settings.ensure_directories()
    display_name = filename or csv_path.name
    # 示例数据集保持在 data/ 根目录（白名单校验），并映射到规范 dataset_id / table_name
    resolve_under(settings.data_dir, csv_path)
    return _ingest_dataframe(
        df,
        dataset_id=dataset_id,
        filename=display_name,
        encoding=encoding,
        file_path=csv_path,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# Agent 工具定义
# ---------------------------------------------------------------------------


class CSVProfilerInput(ToolInput):
    dataset_id: str | None = Field(
        default=None, description="数据集 ID；留空则使用当前会话绑定数据集"
    )
    include_preview: bool = Field(default=True, description="是否返回前 5 行样例预览")
    preview_rows: int = Field(default=5, ge=1, le=20, description="预览行数（1~20）")


class CSVProfilerTool(BaseTool):
    name = "csv_profiler"
    version = "1.0.0"
    description = (
        "读取已上传数据集的画像（Dataset Profile）：总行数、列数、字段名与推断类型、"
        "各列缺失值数量与占比、数值列基础统计（min/max/mean）以及前 5 行样例预览。"
    )
    when_to_use = (
        "在开始分析前了解表结构、可用字段名、字段类型、缺失值与样例取值时使用；"
        "不确定数据集有哪些列或缺失情况时优先调用。"
    )
    when_not_to_use = (
        "不要用于全量聚合计算、分组统计（请用 sql_query 或 pandas_stats），"
        "也不要用于绘制图表（请用 chart_generator）。"
    )
    risk_level = "low"
    is_blocking = True
    timeout_sec = 15.0
    input_model = CSVProfilerInput

    def run(self, params: CSVProfilerInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        dataset_id = params.dataset_id or context.dataset_id
        if not dataset_id:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message="未指定数据集：请先上传 CSV 或加载内置示例数据集",
                repair_hint="请传入 dataset_id，或先调用 POST /api/upload 上传数据后再分析。",
            )
        info = get_dataset_info(context.settings.sqlite_db_path, dataset_id)
        if info is None:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"数据集不存在: {dataset_id}",
                repair_hint="请确认 dataset_id 是否正确；可重新上传 CSV 或调用 /api/datasets/load-sample。",
            )

        profile = info.profile
        data: dict[str, Any] = {
            "dataset_id": info.dataset_id,
            "filename": info.filename,
            "table_name": info.table_name,
            "row_count": info.row_count,
            "col_count": info.col_count,
            "encoding": info.encoding,
            "missing_cells": profile.missing_cells,
            "missing_ratio": profile.missing_ratio,
            "columns": [
                {
                    "name": c.name,
                    "dtype": c.dtype,
                    "null_count": c.null_count,
                    "null_ratio": c.null_ratio,
                    "unique_count": c.unique_count,
                    "min": c.min,
                    "max": c.max,
                    "mean": c.mean,
                    "sample_values": c.sample_values,
                }
                for c in profile.columns
            ],
        }
        if params.include_preview:
            data["preview_columns"] = [c.name for c in profile.columns]
            data["preview"] = profile.preview[: params.preview_rows]

        missing_cols = [c.name for c in profile.columns if c.null_count > 0]
        summary = (
            f"数据集 {info.filename}（表 {info.table_name}）共 {info.row_count} 行 × {info.col_count} 列；"
            f"缺失单元格 {profile.missing_cells} 个（{profile.missing_ratio * 100:.2f}%）"
            + (f"，缺失列: {', '.join(missing_cols)}" if missing_cols else "，无缺失值")
            + "。"
        )
        return ToolOutcome(ok=True, tool_name=self.name, data=data, summary=summary)


csv_profiler_tool = CSVProfilerTool()
default_registry.register(csv_profiler_tool)