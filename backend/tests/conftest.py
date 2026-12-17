"""pytest 公共夹具：离线 mock 模式配置、临时项目目录、2,912 行示例数据集。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# 测试默认走 mock 模式，保证离线可 100% 跑通
os.environ.setdefault("LLM_MODE", "mock")

from app.config import PROJECT_ROOT, Settings, reset_settings_cache  # noqa: E402
from app.storage.database import init_db  # noqa: E402
from app.tools.csv_profiler import ingest_csv_file  # noqa: E402

SAMPLE_CSV_NAME = "sample_ecommerce_sales_2912.csv"
SAMPLE_DATASET_ID = "sample_2912"


@pytest.fixture(scope="session")
def sample_csv_path() -> Path:
    """确保 2,912 行示例 CSV 存在（缺失时调用生成脚本）。"""
    path = PROJECT_ROOT / "data" / SAMPLE_CSV_NAME
    if not path.exists():
        script = PROJECT_ROOT / "scripts" / "generate_sample_data.py"
        subprocess.run([sys.executable, str(script)], check=True, capture_output=True, timeout=180)
    assert path.exists(), "示例 CSV 生成失败"
    return path


@pytest.fixture()
def tmp_settings(tmp_path: Path) -> Settings:
    """所有运行时路径指向 tmp_path 的隔离配置（mock 模式）。"""
    reset_settings_cache()
    settings = Settings(
        llm_mode="mock",
        data_dir=tmp_path / "data",
        upload_dir=tmp_path / "data" / "uploads",
        artifacts_dir=tmp_path / "artifacts" / "charts",
        sqlite_db_path=tmp_path / "data" / "test_agent.db",
        chroma_persist_dir=tmp_path / "chroma_data",
        chroma_enabled=False,
        hitl_timeout_sec=10.0,
        tool_timeout_sec=15.0,
    )
    settings.ensure_directories()
    init_db(settings.sqlite_db_path)
    return settings


@pytest.fixture()
def sample_dataset(tmp_settings: Settings, sample_csv_path: Path):
    """将示例 CSV 复制到隔离 data_dir 并入库，返回 DatasetInfo。"""
    target = tmp_settings.data_dir / SAMPLE_CSV_NAME
    if not target.exists():
        shutil.copyfile(sample_csv_path, target)
    return ingest_csv_file(
        target,
        tmp_settings,
        dataset_id=SAMPLE_DATASET_ID,
        filename=SAMPLE_CSV_NAME,
    )