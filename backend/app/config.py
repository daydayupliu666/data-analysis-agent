"""应用配置：基于 pydantic-settings 读取 .env，并在启动时自动创建本地目录。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/config.py -> parents[2] 即项目根目录
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

_PATH_FIELDS = (
    "data_dir",
    "upload_dir",
    "artifacts_dir",
    "sqlite_db_path",
    "chroma_persist_dir",
)


class Settings(BaseSettings):
    """全局配置。环境变量优先于 .env 文件。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- LLM ----
    llm_mode: Literal["mock", "openai"] = "mock"
    llm_api_key: str = "your_dashscope_api_key_here"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen-max"
    llm_temperature: float = 0.1

    # ---- 路径（相对路径一律相对项目根目录解析）----
    data_dir: Path = Path("./data")
    upload_dir: Path = Path("./data/uploads")
    artifacts_dir: Path = Path("./artifacts/charts")
    sqlite_db_path: Path = Path("./data/agent_platform.db")
    chroma_persist_dir: Path = Path("./chroma_data")
    chroma_enabled: bool = True

    # ---- Agent 与记忆参数 ----
    react_max_steps: int = 4
    plan_max_steps: int = 8
    short_term_window: int = 6
    compression_token_threshold: int = 3000
    tool_timeout_sec: float = 15.0
    hitl_timeout_sec: float = 180.0
    max_upload_mb: int = 20

    # ---- 服务 ----
    backend_host: str = "0.0.0.0"
    backend_port: int = 8000
    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
    )

    @model_validator(mode="after")
    def _resolve_paths(self) -> "Settings":
        for field_name in _PATH_FIELDS:
            raw: Path = getattr(self, field_name)
            p = Path(raw)
            if not p.is_absolute():
                p = PROJECT_ROOT / p
            setattr(self, field_name, p.resolve())
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def ensure_directories(self) -> None:
        """自动创建所有运行时目录（空目录首次运行不报路径错误）。"""
        for d in (
            self.data_dir,
            self.upload_dir,
            self.artifacts_dir,
            self.sqlite_db_path.parent,
            self.chroma_persist_dir,
        ):
            Path(d).mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """测试中修改环境变量后调用，清除缓存。"""
    get_settings.cache_clear()