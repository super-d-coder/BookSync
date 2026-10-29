# -*- coding: utf-8 -*-
"""轮次、进度、按格位查、健康检查。

前端开局会先打这几个，用来决定"显示什么、分母是多少、左边列哪几个轮"。
"""
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from ...api.schemas import (HealthOut, OpenRoundIn, ProgressOut, RoundListItemOut,
                            RoundOut, ScanDetailOut)
from ...domain.stocktake.adapter.port import (ILocationRepository,
                                              IScanRepository)
from ...domain.stocktake.service.query_service import QueryService
from ...types.constants import now_iso


def build_router(*, query: QueryService, scans: IScanRepository,
                 locations: ILocationRepository, engine: str) -> APIRouter:
    from .scan_controller import detail_out          # 复用同一套序列化

    r = APIRouter(prefix="/api/v1", tags=["meta"])

    # ── 健康 ──

    @r.get("/health", response_model=HealthOut, summary="健康检查")
    def health() -> HealthOut:
        rnd = scans.current_round()
        return HealthOut(ok=True, cells=locations.count_cells(),
                         engine=engine, round_id=rnd.round_id if rnd else None)

    # ── 轮次 ──

    @r.get("/rounds", response_model=List[RoundListItemOut],
           summary="全部轮次（管理端左栏）")
    def list_rounds() -> List[RoundListItemOut]:
        return [RoundListItemOut(round_id=v.round.round_id, name=v.round.name,
                                 status=v.round.status, started_at=v.round.started_at,
                                 closed_at=v.round.closed_at,
                                 done_cells=v.done_cells, total_cells=v.total_cells)
                for v in query.list_rounds()]

    @r.get("/rounds/current", response_model=RoundOut, summary="当前轮次")
    def current_round() -> RoundOut:
        rnd = scans.current_round()
        if rnd is None:
            raise HTTPException(404, "现在没有 open 的轮次（开一个，或提交一张照片会自动建）")
        return RoundOut(round_id=rnd.round_id, name=rnd.name, status=rnd.status,
                        started_at=rnd.started_at, closed_at=rnd.closed_at)

    @r.post("/rounds", response_model=RoundOut, status_code=201,
            summary="开一轮（同时只能有一个 open）")
    def open_round(body: OpenRoundIn) -> RoundOut:
        if scans.current_round() is not None:
            raise HTTPException(409, "已经有一个进行中的轮次，先关掉它")
        rid = scans.open_round(body.name.strip(), now_iso())
        got = next((x for x in scans.list_rounds() if x.round_id == rid), None)
        if got is None:
            raise HTTPException(500, "轮次建好了但查不到")
        return RoundOut(round_id=got.round_id, name=got.name, status=got.status,
                        started_at=got.started_at, closed_at=got.closed_at)

    @r.post("/rounds/{round_id}/close", response_model=RoundOut, summary="关轮")
    def close_round(round_id: int) -> RoundOut:
        got = next((x for x in scans.list_rounds() if x.round_id == round_id), None)
        if got is None:
            raise HTTPException(404, f"round_id={round_id} 不存在")
        if got.status != "open":
            raise HTTPException(409, "这一轮已经关了")
        scans.close_round(round_id, now_iso())
        got = next(x for x in scans.list_rounds() if x.round_id == round_id)
        return RoundOut(round_id=got.round_id, name=got.name, status=got.status,
                        started_at=got.started_at, closed_at=got.closed_at)

    # ── 进度 ──

    @r.get("/progress", response_model=ProgressOut, summary="本轮进度")
    def progress(round_id: Optional[int] = Query(None, description="不传 = 当前轮")) -> ProgressOut:
        rnd = scans.current_round()
        rid = round_id if round_id is not None else (rnd.round_id if rnd else None)
        if rid is None:
            raise HTTPException(404, "没有可用的轮次")
        p = query.progress(rid)
        return ProgressOut(round_id=rid,
                           round_name=rnd.name if rnd and rnd.round_id == rid else "",
                           **p)

    @r.get("/cells/count", summary="格位总数（进度的分母）")
    def cells_count() -> dict:
        return {"total": locations.count_cells()}

    # ── 按格位查 ──

    @r.get("/cells/{code}", response_model=ScanDetailOut,
           summary="这一格现在读到什么（本轮最新的 done）")
    def cell_now(code: str, round_id: Optional[int] = Query(None)) -> ScanDetailOut:
        v = query.cell_now(code, round_id=round_id)
        if v is None:
            raise HTTPException(404, f"{code} 这一格本轮还没有读完的拍摄"
                                     "（可能没拍，也可能拍了但被拒）")
        return detail_out(v)

    return r
