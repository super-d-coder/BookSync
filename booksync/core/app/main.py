# -*- coding: utf-8 -*-
"""FastAPI 装配。跑起来：

    python -m booksync.core.app.main
    # 或者
    uvicorn booksync.core.app.main:app --host 0.0.0.0 --port 8000

三个入口：
    /            管理端（旧版，抽屉式）
    /app         新管理端（队友做的 pc.html，按面看 48 格网格）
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
        files=c.files, locations=c.locations, titles=c.titles,
        manual=c.manual_service, library=c.library))
    app.include_router(query_controller.build_router(
        query=c.query_service, scans=c.scans,
        locations=c.locations, engine=settings.ENGINE,
        reconcile=c.reconcile_service, titles=c.titles,
        cell_infer=c.cell_infer))
    app.include_router(action_controller.build_router(
        actions=c.action_service, scans=c.scans, locations=c.locations))

    # 馆方清单 15MB，首次读要 1.1 秒。放启动期，别让第一个请求背这个延迟。
    try:
        c.catalog.all_sides()
    except Exception as e:                      # noqa: BLE001
        log.warning("馆方清单读取失败（对账会显示「无馆方数据」）：%s", e)
    try:
        log.info("题名索引就绪：%s", c.titles.stats())
    except Exception as e:                      # noqa: BLE001
        log.warning("题名索引建不起来（书名只能用识别结果）：%s", e)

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
        # 根路径直接给新界面。旧管理端还留着（/index.html、/compare.html），
        # 但**不能让它占着 `/`** —— 打开根路径看到旧界面，会以为新界面没生效。
        @app.get("/", include_in_schema=False)
        def root_index() -> RedirectResponse:
            return RedirectResponse("/v2/pc.html")

        # 队友做的新界面（pc / detail / shoot），接口由 web/v2/assets/api.js 翻译
        @app.get("/app", include_in_schema=False)
        @app.get("/app/", include_in_schema=False)
        def app_index() -> RedirectResponse:
            return RedirectResponse("/v2/pc.html")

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
    # 现场要一眼看出自己在哪个"格号策略"上 —— 这套规则来回答过两次，
    # 出问题时第一件事就是确认跑的是哪一版（2026-11-09）。
    from ...domain.stocktake.service.reading_service import AUTO_REBIND as _auto
    print("格号策略：", ("反推自动改格（旧，适合没贴条码的馆）"
                       if _auto else
                       "人选优先 + 反推只提示（新，层板有条码时用这个）"))
    print("           切换：BOOKSYNC_AUTO_REBIND=1 用旧的 / =0 用新的（默认）")
    uvicorn.run(app, host="0.0.0.0", port=8000)
