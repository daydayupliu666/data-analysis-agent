"""数据集上传、示例数据加载与数据集列表接口。"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from app.api.state import get_state
from app.config import PROJECT_ROOT
from app.schemas.dataset import DatasetInfo
from app.tools.csv_profiler import ingest_csv_bytes, ingest_csv_file

router = APIRouter(prefix="/api", tags=["datasets"])

SAMPLE_DATASET_ID = "sample_2912"
SAMPLE_FILENAME = "sample_ecommerce_sales_2912.csv"


def _dataset_payload(info: DatasetInfo) -> dict[str, Any]:
    return {
        "dataset_id": info.dataset_id,
        "filename": info.filename,
        "table_name": info.table_name,
        "row_count": info.row_count,
        "col_count": info.col_count,
        "encoding": info.encoding,
        "created_at": info.created_at,
        "profile": info.profile.model_dump(mode="json"),
    }


@router.post("/upload")
async def upload_csv(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    state = get_state(request)
    settings = state.settings
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    max_bytes = int(settings.max_upload_mb) * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=413, detail=f"文件超过大小限制（{settings.max_upload_mb} MB）"
        )
    try:
        info = await asyncio.to_thread(
            ingest_csv_bytes, content, file.filename or "upload.csv", settings
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"CSV 解析入库失败: {exc}") from exc
    return _dataset_payload(info)


@router.post("/datasets/load-sample")
async def load_sample(request: Request) -> dict[str, Any]:
    state = get_state(request)
    settings = state.settings
    csv_path = settings.data_dir / SAMPLE_FILENAME
    if not csv_path.exists():
        script = PROJECT_ROOT / "scripts" / "generate_sample_data.py"
        if not script.exists():
            raise HTTPException(status_code=500, detail="示例数据生成脚本不存在")
        try:
            settings.data_dir.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(
                subprocess.run,
                [sys.executable, str(script), "--output", str(csv_path)],
                check=True,
                capture_output=True,
                timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"生成示例数据失败: {exc}") from exc
        if not csv_path.exists():
            raise HTTPException(status_code=500, detail="示例数据生成后仍不存在")
    try:
        info = await asyncio.to_thread(
            ingest_csv_file,
            csv_path,
            settings,
            dataset_id=SAMPLE_DATASET_ID,
            filename=SAMPLE_FILENAME,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"加载示例数据集失败: {exc}") from exc
    return _dataset_payload(info)


@router.get("/datasets")
async def list_datasets(request: Request) -> list[dict[str, Any]]:
    state = get_state(request)
    return await asyncio.to_thread(state.repository.list_datasets)