"""FastAPI 应用入口：配置 CORS、挂载 REST 与 SSE 路由、管理应用生命周期。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import artifacts, chat_stream, health, hitl, logs, tools, upload
from app.api.state import AppState, create_app_state
from app.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if getattr(app.state, "platform", None) is None:
            app.state.platform = await asyncio.to_thread(create_app_state, resolved_settings)
        try:
            yield
        finally:
            state: AppState | None = getattr(app.state, "platform", None)
            if state is not None:
                try:
                    await state.engine.aclose()
                except Exception:  # noqa: BLE001
                    pass

    app = FastAPI(
        title="AI Agent 智能数据分析助手",
        description="面向 CSV 数据的 AI Agent 智能任务编排平台（ReAct + Plan-and-Execute 双模式）",
        version=health.APP_VERSION,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(upload.router)
    app.include_router(chat_stream.router)
    app.include_router(hitl.router)
    app.include_router(tools.router)
    app.include_router(logs.router)
    app.include_router(artifacts.router)
    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    _settings = get_settings()
    uvicorn.run("app.main:app", host=_settings.backend_host, port=_settings.backend_port, reload=False)