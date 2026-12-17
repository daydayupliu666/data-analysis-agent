"""应用级状态装配：Settings / Repository / LongTermMemory / ToolRegistry / HitlManager / AgentEngine。"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from app.agent.engine import AgentEngine
from app.config import Settings, get_settings
from app.guardrails.hitl import HitlManager
from app.memory.long_term import LongTermMemory
from app.storage.database import init_db
from app.storage.repository import Repository
from app.tools import CORE_TOOL_NAMES  # noqa: F401 - 导入即触发内置工具注册
from app.tools.registry import ToolRegistry, get_default_registry


@dataclass
class AppState:
    settings: Settings
    repository: Repository
    long_term: LongTermMemory
    registry: ToolRegistry
    hitl_manager: HitlManager
    engine: AgentEngine


def create_app_state(settings: Settings | None = None) -> AppState:
    """装配一套完整运行时组件（同步，供 lifespan 经 asyncio.to_thread 调用）。"""
    settings = settings or get_settings()
    settings.ensure_directories()
    init_db(settings.sqlite_db_path)
    repository = Repository(settings.sqlite_db_path)
    long_term = LongTermMemory(
        repository,
        settings.chroma_persist_dir,
        chroma_enabled=settings.chroma_enabled,
    )
    registry = get_default_registry()
    hitl_manager = HitlManager(settings.sqlite_db_path, timeout_sec=settings.hitl_timeout_sec)
    registry.hitl_manager = hitl_manager
    engine = AgentEngine(
        settings,
        registry=registry,
        repository=repository,
        long_term=long_term,
        hitl_manager=hitl_manager,
    )
    return AppState(
        settings=settings,
        repository=repository,
        long_term=long_term,
        registry=registry,
        hitl_manager=hitl_manager,
        engine=engine,
    )


def get_state(request: Request) -> AppState:
    """获取（必要时懒初始化）应用状态；便于不依赖 lifespan 的测试客户端复用。"""
    app = request.app
    state = getattr(app.state, "platform", None)
    if state is None:
        settings = getattr(app.state, "settings", None)
        state = create_app_state(settings)
        app.state.platform = state
    return state


def peek_state(app) -> AppState | None:
    return getattr(app.state, "platform", None)