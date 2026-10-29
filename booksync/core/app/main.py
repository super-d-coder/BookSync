# -*- coding: utf-8 -*-
"""FastAPI 装配。跑起来：

    python -m booksync.core.app.main
    # 或者
    uvicorn booksync.core.app.main:app --host 0.0.0.0 --port 8000

三个入口：
    /            管理端（PC 就是它，手机也能看）
    /m.html      拍摄端（手机）
    /docs        接口文档（自动生成）

后台识别线程默认启动（BOOKSYNC_WORKER=0 可关），所以上传完不用再手动跑命令。
"""
import logging
import os
import sys

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from ..trigger.http import action_controller, query_controller, scan_controller
from ..trigger.job import scan_worker
from . import settings
from .container import Container, build

log = logging.getLogger("booksync")


def create_app(container: Container = None, start_worker: bool = None) -> FastAPI:
    c = container or build()

    app = FastAPI(
        title="BookSync 清点",
        version="0.1",
        description="馆员拍照 → 后台读书 → 和馆方清单对账。"
                    "接口契约见 `core/api/schemas.py`。",
    )

    # 前端可能跑在别的端口 / 局域网另一台机器上，内网工具就全放开
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"], allow_credentials=False,
        allow_methods=["*"], allow_headers=["*"],
    )

    app.include_router(scan_controller.build_router(
        query=c.query_service, scan_service=c.scan_service,
        files=c.files, locations=c.locations))
    app.include_router(query_controller.build_router(
        query=c.query_service, scans=c.scans,
        locations=c.locations, engine=settings.ENGINE))
    app.include_router(action_controller.build_router(actions=c.action_service))

    @app.get("/api", include_in_schema=False)
    def api_index() -> dict:
        return {"service": "BookSync", "docs": "/docs",
                "api": "/api/v1", "cells": c.locations.count_cells()}

    # ── 后台识别线程 ──

    if start_worker is None:
        start_worker = os.environ.get("BOOKSYNC_WORKER", "1") != "0"
    if start_worker:
        w = scan_worker.start_background(c.scans, c.reading_service)
        app.state.worker = w
        log.info("后台识别线程已启动（BOOKSYNC_WORKER=0 可关）")

    # ── 前端静态文件（必须最后 mount，否则会盖住 /api） ──

    if settings.WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(settings.WEB_DIR), html=True),
                  name="web")
    else:
        @app.get("/", include_in_schema=False)
        def no_web() -> RedirectResponse:
            return RedirectResponse("/docs")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print("管理端： http://localhost:8000")
    print("拍摄端： http://localhost:8000/m.html")
    print("接口文档： http://localhost:8000/docs")
    uvicorn.run(app, host="0.0.0.0", port=8000)
