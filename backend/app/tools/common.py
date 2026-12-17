"""工具共享辅助函数：JSON 安全转换与表格结果规范化。"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

_SAFE_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def json_safe(value: Any) -> Any:
    """将 NumPy/Pandas/Decimal/日期等类型转换为可 JSON 序列化的原生类型。"""
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    try:
        if pd.isna(value) is True:
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (str, np.str_)):
        return str(value)
    return str(value)


def validate_table_name(table_name: str) -> str:
    if not table_name or not _SAFE_TABLE_NAME.match(table_name):
        raise ValueError(f"非法表名: {table_name!r}")
    return table_name


def dataframe_to_table(df: pd.DataFrame, max_rows: int = 100) -> dict[str, Any]:
    """DataFrame -> {columns, rows, row_count, truncated}。"""
    total = int(len(df))
    view = df.head(max_rows)
    columns = [str(c) for c in view.columns]
    rows = [
        [json_safe(v) for v in row]
        for row in view.itertuples(index=False, name=None)
    ]
    return {
        "columns": columns,
        "rows": rows,
        "row_count": total,
        "truncated": total > max_rows,
    }


def normalize_result(result: Any, max_rows: int = 100) -> dict[str, Any]:
    """把 pandas_stats 的 result（DataFrame / Series / dict / list / 标量）统一为表格结构。"""
    if result is None:
        return {"columns": [], "rows": [], "row_count": 0, "truncated": False}

    if isinstance(result, pd.DataFrame):
        return dataframe_to_table(result, max_rows)

    if isinstance(result, pd.Series):
        name = str(result.name) if result.name is not None else "value"
        if isinstance(result.index, pd.RangeIndex):
            frame = result.to_frame(name=name).reset_index(drop=True)
        else:
            idx_names = [str(n) if n is not None else "index" for n in result.index.names]
            frame = result.rename(name).reset_index()
            if len(frame.columns) == len(idx_names) + 1:
                frame.columns = idx_names + [name]
        return dataframe_to_table(frame, max_rows)

    if isinstance(result, dict):
        if all(not isinstance(v, (list, tuple, dict, pd.Series, pd.DataFrame)) for v in result.values()):
            frame = pd.DataFrame(
                {"key": [str(k) for k in result.keys()], "value": [json_safe(v) for v in result.values()]}
            )
            return dataframe_to_table(frame, max_rows)
        try:
            frame = pd.DataFrame(result)
            return dataframe_to_table(frame, max_rows)
        except Exception:  # noqa: BLE001
            return {
                "columns": ["key", "value"],
                "rows": [[str(k), json_safe(v)] for k, v in result.items()][:max_rows],
                "row_count": len(result),
                "truncated": len(result) > max_rows,
            }

    if isinstance(result, (list, tuple)):
        if not result:
            return {"columns": [], "rows": [], "row_count": 0, "truncated": False}
        if all(isinstance(item, dict) for item in result):
            return dataframe_to_table(pd.DataFrame(list(result)), max_rows)
        if all(isinstance(item, (list, tuple)) for item in result):
            width = max(len(item) for item in result)
            cols = [f"col_{i + 1}" for i in range(width)]
            return dataframe_to_table(pd.DataFrame([list(r) for r in result], columns=cols), max_rows)
        return {
            "columns": ["value"],
            "rows": [[json_safe(item)] for item in result[:max_rows]],
            "row_count": len(result),
            "truncated": len(result) > max_rows,
        }

    # 标量
    return {
        "columns": ["value"],
        "rows": [[json_safe(result)]],
        "row_count": 1,
        "truncated": False,
    }