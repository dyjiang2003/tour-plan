"""FastAPI 应用入口:uvicorn app.api.server:app --reload

API 在 /api/v1 下;web/ 目录的静态单页托管在 /。
"""
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routes import router


def create_app() -> FastAPI:
    app = FastAPI(title="Tour Plan API", version="0.2.0")
    app.include_router(router, prefix="/api/v1")
    # 静态页托管放最后,保证 /api/v1 路由优先匹配
    app.mount("/", StaticFiles(directory="web", html=True), name="web")
    return app


app = create_app()
