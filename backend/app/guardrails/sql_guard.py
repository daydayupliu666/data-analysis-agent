"""只读 SQL 防注入护栏（docs/02 §7.1）。

多层防护：
1. 去除 SQL 注释（-- ... 与 /* ... */）后校验仅包含单条语句（禁止分号拼接）；
2. 首关键词必须为 SELECT 或 WITH；
3. 正则黑名单拦截 DROP/DELETE/UPDATE/INSERT/... 等高危关键词；
4. 连接层使用 SQLite URI 只读模式（?mode=ro）物理禁止写入，.as_posix() 兼容 Windows 路径。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from app.guardrails.errors import SQLSecurityError

_BLOCKED_KEYWORDS = re.compile(
    r"\b("
    r"DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|"
    r"PRAGMA|VACUUM|LOAD_EXTENSION|REINDEX|SAVEPOINT|RELEASE|BEGIN|COMMIT|ROLLBACK"
    r")\b",
    re.IGNORECASE,
)

_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_FIRST_KEYWORD = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)


def strip_sql_comments(sql: str) -> str:
    """去除 -- 行注释与 /* */ 块注释。"""
    cleaned = _BLOCK_COMMENT.sub(" ", sql)
    cleaned = _LINE_COMMENT.sub(" ", cleaned)
    return cleaned


def validate_readonly_sql(sql: str) -> str:
    """校验 SQL 是否为单条只读查询；通过则返回去除注释与末尾分号后的 SQL。

    失败抛出 SQLSecurityError。
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SQLSecurityError(
            "SQL 不能为空",
            repair_hint="请提供一条只读 SELECT 或 WITH 查询语句。",
        )
    if "\x00" in sql:
        raise SQLSecurityError(
            "SQL 包含非法空字节",
            repair_hint="请提供合法的纯文本只读 SELECT 查询。",
        )

    cleaned = strip_sql_comments(sql).strip()
    if not cleaned:
        raise SQLSecurityError(
            "SQL 仅包含注释，没有可执行语句",
            repair_hint="请提供一条只读 SELECT 或 WITH 查询语句。",
        )

    # 允许末尾单个分号，但禁止任何分号拼接多语句
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if ";" in cleaned:
        raise SQLSecurityError(
            "禁止使用分号拼接多条 SQL 语句",
            repair_hint="请拆分为单条只读 SELECT 查询，每次只提交一条语句。",
        )

    if not _FIRST_KEYWORD.match(cleaned):
        raise SQLSecurityError(
            "只允许执行 SELECT 或 WITH 开头的只读查询",
            repair_hint="请改写为 SELECT ... 或 WITH ... SELECT ... 形式的只读查询。",
        )

    match = _BLOCKED_KEYWORDS.search(cleaned)
    if match:
        keyword = match.group(1).upper()
        raise SQLSecurityError(
            f"检测到被禁止的写操作或危险关键词: {keyword}",
            repair_hint="sql_query 仅支持只读查询，禁止任何写操作与结构变更；如需统计分析请改用 pandas_stats。",
        )

    return cleaned


def connect_readonly(db_path: Path | str) -> sqlite3.Connection:
    """以 SQLite URI 只读模式打开数据库（物理只读）。"""
    resolved = Path(db_path).resolve()
    if not resolved.exists():
        raise SQLSecurityError(
            f"数据库文件不存在: {resolved}",
            repair_hint="请确认数据集已成功上传并入库。",
        )
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
    except sqlite3.Error:
        pass
    return conn