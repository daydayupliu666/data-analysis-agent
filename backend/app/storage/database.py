"""SQLite 数据库初始化与连接管理（7 张核心表）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

CORE_TABLES = [
    "datasets",
    "sessions",
    "messages",
    "runs",
    "run_steps",
    "long_term_memories",
    "hitl_approvals",
]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS datasets (
    dataset_id   TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    file_path    TEXT NOT NULL,
    row_count    INTEGER NOT NULL DEFAULT 0,
    col_count    INTEGER NOT NULL DEFAULT 0,
    profile_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id   TEXT PRIMARY KEY,
    dataset_id   TEXT,
    title        TEXT,
    summary_text TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     TEXT NOT NULL,
    run_id         TEXT,
    role           TEXT NOT NULL,
    content        TEXT NOT NULL,
    token_estimate INTEGER NOT NULL DEFAULT 0,
    is_compressed  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);

CREATE TABLE IF NOT EXISTS runs (
    run_id             TEXT PRIMARY KEY,
    session_id         TEXT NOT NULL,
    dataset_id         TEXT,
    user_query         TEXT NOT NULL,
    route_mode         TEXT,
    route_reason       TEXT,
    status             TEXT NOT NULL DEFAULT 'running',
    step_count         INTEGER NOT NULL DEFAULT 0,
    prompt_tokens      INTEGER NOT NULL DEFAULT 0,
    completion_tokens  INTEGER NOT NULL DEFAULT 0,
    total_tokens       INTEGER NOT NULL DEFAULT 0,
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    duration_ms        INTEGER NOT NULL DEFAULT 0,
    chroma_degraded    INTEGER NOT NULL DEFAULT 0,
    report_json        TEXT,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id);

CREATE TABLE IF NOT EXISTS run_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    step_index  INTEGER NOT NULL DEFAULT 0,
    step_type   TEXT NOT NULL,
    tool_name   TEXT,
    input_json  TEXT,
    output_json TEXT,
    ok          INTEGER NOT NULL DEFAULT 1,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_steps_run ON run_steps(run_id);

CREATE TABLE IF NOT EXISTS long_term_memories (
    memory_id     TEXT PRIMARY KEY,
    session_id    TEXT,
    memory_type   TEXT NOT NULL DEFAULT 'preference',
    content       TEXT NOT NULL,
    keywords      TEXT NOT NULL DEFAULT '',
    chroma_synced INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hitl_approvals (
    approval_id    TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL,
    tool_name      TEXT NOT NULL,
    arguments_json TEXT NOT NULL DEFAULT '{}',
    reason         TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'pending',
    comment        TEXT,
    created_at     TEXT NOT NULL,
    resolved_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_hitl_run ON hitl_approvals(run_id);
"""


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    """打开一个 SQLite 连接（每个调用方独立连接，线程安全）。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    return conn


def init_db(db_path: Path | str) -> None:
    """首次启动自动 CREATE TABLE IF NOT EXISTS。"""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def list_tables(db_path: Path | str) -> list[str]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]
    finally:
        conn.close()