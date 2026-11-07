# -*- coding: utf-8 -*-
"""轮次、进度、按格位查、健康检查。

前端开局会先打这几个，用来决定"显示什么、分母是多少、左边列哪几个轮"。
"""
import csv
import io
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, Response

from ...api.schemas import (CellGuessCandidateOut, CellGuessOut,
                            FieldCheckListOut, ExtraBookOut, GridCellOut, GridOut, GridStatsOut,
                            HealthOut, MissingBookOut, OpenRoundIn, ProgressOut,
                            RoundListItemOut, RoundOut, SuggestItemOut,
                            ScanDetailOut, SideDetailOut,
                            SideListOut, SideOut, SuggestOut)
from ...domain.stocktake.adapter.port import (ILocationRepository,
                                              IScanRepository,
                                              ITitleLookupPort)
from ...domain.stocktake.service.cell_infer_service import CellInferService
from ...domain.stocktake.service.query_service import QueryService
from ...domain.stocktake.service.reconcile_service import ReconcileService
from ...types.constants import now_iso
from ...types.exception import NotFoundError


def _side_out(r) -> SideOut:
    return SideOut(side_code=r.side_code, floor=r.floor,
                   cells_total=r.cells_total, cells_done=r.cells_done,
                   cells_reviewed=r.cells_reviewed,
                   status=r.status, has_catalog=r.has_catalog,
                   catalog_volumes=r.catalog_volumes, catalog_titles=r.catalog_titles,
                   read_volumes=r.read_volumes, read_titles=r.read_titles,
                   pending=r.pending, diff=r.diff)


def build_router(*, query: QueryService, scans: IScanRepository,
                 locations: ILocationRepository, engine: str,
                 reconcile: ReconcileService,
                 titles: Optional[ITitleLookupPort] = None,
                 cell_infer: Optional[CellInferService] = None) -> APIRouter:
    from .scan_controller import detail_out          # 复用同一套序列化

    r = APIRouter(prefix="/api/v1", tags=["meta"])

    @r.get("/field-checks", response_model=FieldCheckListOut, summary="本轮需要现场核查的书")
    def field_checks(round_id: Optional[int] = Query(None),
                     side: Optional[str] = Query(None),
                     page: int = Query(1, ge=1),
                     page_size: int = Query(30, ge=1, le=100),
                     include_resolved: bool = Query(False)) -> FieldCheckListOut:
        try:
            return FieldCheckListOut(**query.field_checks(
                _resolve_round(scans, round_id), side, page, page_size, include_resolved))
        except NotFoundError as e:
            raise HTTPException(e.http_status, e.message)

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

    @r.delete("/rounds/{round_id}", summary="删一个空轮次（有拍摄/处置的不许删）")
    def delete_round(round_id: int) -> dict:
        got = next((x for x in scans.list_rounds() if x.round_id == round_id), None)
        if got is None:
            raise HTTPException(404, f"round_id={round_id} 不存在")
        if not scans.delete_round(round_id):
            raise HTTPException(
                409, "这一轮里已经有拍摄或处置记录 —— 那是清点证据，不能删。"
                     "有数据的轮次只能「关轮」，历史留着。")
        return {"ok": True, "round_id": round_id}

    # ── 进度 ──

    @r.get("/progress", response_model=ProgressOut, summary="本轮进度")
    def progress(round_id: Optional[int] = Query(None, description="不传 = 当前轮")) -> ProgressOut:
        rnd = scans.current_round()
        rid = round_id if round_id is not None else (rnd.round_id if rnd else None)
        if rid is None:
            raise HTTPException(404, "没有可用的轮次")
        # 轮次名要按 rid 查：不传 round_id 时用当前轮，传了就可能是历史轮，
        # 直接拿 rnd.name 会让历史轮的标题变成空字符串。
        name = next((x.name for x in scans.list_rounds() if x.round_id == rid), None)
        if name is None:
            raise HTTPException(404, f"round_id={rid} 不存在")
        p = query.progress(rid)
        return ProgressOut(round_id=rid, round_name=name, **p)

    @r.get("/cells/count", summary="格位总数（进度的分母）")
    def cells_count() -> dict:
        return {"total": locations.count_cells()}

    # ── 按格位查 ──

    @r.get("/cells/{code}", response_model=ScanDetailOut,
           summary="这一格现在读到什么（新拍的优先；没拍过也返回 200）")
    def cell_now(code: str, round_id: Optional[int] = Query(None)) -> ScanDetailOut:
        v = query.cell_now(code, round_id=round_id)
        if v is None:
            raise HTTPException(404, f"系统里没有 {code} 这一格，或者现在没有进行中的轮次")
        return detail_out(v, titles)

    # ── 面级对账（管理端主视图）──

    @r.get("/sides", response_model=SideListOut,
           summary="全部 130 个面的概况与对账结果")
    def list_sides(round_id: Optional[int] = Query(None)) -> SideListOut:
        rid = _resolve_round(scans, round_id)
        rs = reconcile.all_sides(rid)
        by = {}
        for x in rs:
            by[x.status] = by.get(x.status, 0) + 1
        totals = {
            "sides_total": len(rs),
            "sides_unshot": by.get("unshot", 0),
            "sides_partial": by.get("partial", 0),
            "sides_reconciled": by.get("reconciled", 0),
            "sides_no_catalog": by.get("no_catalog", 0),
            "cells_total": sum(x.cells_total for x in rs),
            "cells_done": sum(x.cells_done for x in rs),
            "cells_reviewed": sum(x.cells_reviewed for x in rs),
            "diff_total": sum(x.diff for x in rs),
            "catalog_titles_total": sum(x.catalog_titles for x in rs),
        }
        # 识别率：读全 + 没被人工改号 + 没标「读不出」 的条数 / 引擎读到的总条数。
        # 人一改号这个数当场下降 —— 这就是它和"读全率"的区别（见 repo.round_read_stats）。
        read = scans.round_read_stats(rid)
        totals["read_total"] = read["total"]
        totals["read_ok"] = read["ok"]
        totals["read_rate"] = (
            round(read["ok"] * 100.0 / read["total"], 1) if read["total"] else None)
        return SideListOut(round_id=rid, catalog_source=reconcile.catalog.source,
                           sides=[_side_out(x) for x in rs], totals=totals)

    @r.get("/catalog/suggest", response_model=SuggestOut,
           summary="改号候选：库里存在、且与它差一个字符的索书号")
    def suggest(call_no: str = Query(..., description="当前读到的号，如 J80/B571"),
                side: Optional[str] = Query(None, description="限定在哪个面里找，如 34B")) -> SuggestOut:
        items = reconcile.suggest(call_no, side)
        return SuggestOut(call_no=call_no, side_code=side,
                          has_catalog=reconcile.has_catalog(side),
                          candidates=[x["call_no"] for x in items],
                          items=[SuggestItemOut(call_no=x["call_no"], title=x["title"])
                                 for x in items])

    @r.get("/grid", response_model=GridOut,
           summary="一个面的格列表 + 状态（管理端网格）")
    def grid(round_id: Optional[int] = Query(None),
             side: str = Query(..., description="面，如 34B"),
             state: str = Query("all", description="all / unshot / processing / "
                                                  "pending / processed / error"),
             q: str = Query("", description="按格位码搜"),
             sort: str = Query("asc", description="asc / desc")) -> GridOut:
        rid = _resolve_round(scans, round_id)
        try:
            g = query.grid(rid, side, state=state, q=q, sort=sort)
        except NotFoundError as e:
            raise HTTPException(e.http_status, e.message)
        # 馆方登记为空的格（`------`）= 真的没书，拍摄端标灰跳过。
        # 没装配反推服务、或这一面没这份数据时给空列表 —— 前端不做任何标记。
        no_book: List[str] = []
        if cell_infer is not None:
            blank = getattr(cell_infer.ranges, "blank_of_side", None)
            if blank is not None:
                try:
                    no_book = sorted(blank(g.side_code))
                except Exception:              # noqa: BLE001 - 标灰失败不该挡整页
                    no_book = []
        return GridOut(
            round_id=g.round_id, side_code=g.side_code,
            stats=GridStatsOut(**g.stats),
            cells=[GridCellOut(cell_code=c.code, col=c.col_no, row=c.row_no,
                               state=c.state, scan_id=c.scan_id,
                               captured_at=c.captured_at,
                               capture_count=c.capture_count, book_count=c.book_count,
                               done_count=c.done_count, pending_count=c.pending_count,
                               unreadable_count=c.unreadable_count,
                               cell_empty=c.cell_empty)
                   for c in g.cells],
            no_book=no_book)

    @r.get("/sides/{side_code}/infer", response_model=CellGuessOut,
           summary="拿一次拍摄的读数反推它在哪一格（I 类没贴条码）")
    def infer_cell(side_code: str, scan_id: int = Query(..., description="要反推的拍摄")):
        """**只给建议，不改数据。** 认对了由拍摄页决定采不采信。

        为什么必须带面：全馆 6417 格一起找，一个号会命中十几个格（不同面的号段相同），
        实测 0/6；限定面内 5/6。所以这个接口没有"不带面"的用法。
        """
        if cell_infer is None:
            raise HTTPException(503, "反推格号没装配")
        scan = scans.get(scan_id)
        if scan is None:
            raise HTTPException(404, f"scan_id={scan_id} 不存在")
        code = (side_code or "").strip().upper()
        side = next((s for s in locations.list_sides() if s.side_code == code), None)
        if side is None:
            raise HTTPException(404, f"没有 {code} 这一面")
        guess = cell_infer.guess_for_scan(scan_id, code)
        cur = scan.cell_code
        have = cell_infer.ranges.ranges_of_side(code)
        return CellGuessOut(
            side_code=code, scan_id=scan_id,
            cell_code=guess.cell_code,
            current_cell_code=cur,
            agrees=bool(guess.cell_code and cur and guess.cell_code.upper() == cur.upper()),
            confident=guess.confident,
            votes=guess.votes, total=guess.total,
            candidates=[CellGuessCandidateOut(cell_code=g, votes=v)
                        for g, v in guess.candidates],
            cells_with_range=len(have),
            # 当前格自己不在分母里时，反推必然指向别人 —— 那不是"认错了"，
            # 是"这格没登记"。不区分开会把人吓得把好格改坏。
            current_in_range=bool(cur and cur.upper() in have),
        )

    # ── 导出 ────────────────────────────────────────────────

    @r.get("/export/readings.csv", summary="导出识别清单（一本一行，含复本）")
    def export_readings(round_id: Optional[int] = Query(None),
                        side: Optional[str] = Query(None, description="不传=全库")):
        """把这一轮**读到的所有书**导成 CSV，拿去架上逐本核对。

        口径（2026-11-05 定，当天又补了两条）：
          · **读到了就算一本**，不管读全没读全、有没有疑点；
          · **复本不去重**：同一格两本同索书号是复本，去掉就变成"少一本"；
          · **一格只出一份**：同一格先后拍过好几次，只导最近一次完成的，
            旧拍摄一行都不出（否则同一格几套读数互相打架）；
          · **一个字都没读出来的不出**：检测到书脊但索书号一截都没读到，
            在清单里就是空行，没法核对；
          · 人工改过号的，单独一列写"人工改号"，不改原来的识别结果 ——
            两个都要留着，否则事后分不清"机器读错"还是"人填错"；
          · 书名：引擎读到优先，读不到就拿索书号去馆藏清单反查，
            查不到（含多卷书没读卷次）留空，不猜。
        """
        rid = _resolve_round(scans, round_id)
        code = (side or "").strip().upper() or None
        rows = query.export_rows(rid, code)

        src_label = {"ocr": "识别", "manual": "补录"}
        act_label = {"correct": "改号", "unreadable": "读不出",
                     "wrong_shelf": "待归位", "confirm": "看完",
                     "empty": "空架", "revoke": "撤销"}
        st_label = {"done": "正常", "rejected": "异常待定格"}

        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["面", "格", "列", "行", "格内序号", "索书号", "分类号", "种次号",
                    "卷次", "书名", "来源", "人工改号", "处置", "状态",
                    "scan_id", "拍摄时间", "操作人"])
        for x in rows:
            w.writerow([x["side_code"], x["cell_code"], x["col"], x["row"], x["seq"],
                        x["call_no"], x["cls"], x["cutter"], x["volume"],
                        x["title"], src_label.get(x["source"], x["source"]),
                        x["corrected"], act_label.get(x["action"], x["action"]),
                        st_label.get(x["scan_status"], x["scan_status"]),
                        x["scan_id"], x["captured_at"], x["operator"]])
        # BOM：不加这一字节，Excel 双击打开中文全是乱码（实测）
        body = "\ufeff" + buf.getvalue()
        tag = f"-{code}" if code else ""
        return Response(
            content=body.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="booksync-readings-r{rid}{tag}.csv"'})

    @r.get("/sides/{code}", response_model=SideDetailOut,
           summary="单个面的对账明细：缺哪些、多哪些")
    def side_detail(code: str,
                    round_id: Optional[int] = Query(None)) -> SideDetailOut:
        rid = _resolve_round(scans, round_id)
        try:
            x = reconcile.side(rid, code)
        except NotFoundError as e:
            # 码打错 / 这一面没建档 → 404。以前这里没接，整个请求变成 500，
            # 前端只会显示"加载失败"，看不出是"这个面不存在"（2026-11-07）。
            raise HTTPException(404, str(e)) from e
        base = _side_out(x).model_dump()
        return SideDetailOut(
            **base,
            missing=[MissingBookOut(call_no=m.call_no, title=m.title) for m in x.missing],
            extra=[ExtraBookOut(call_no=e.call_no, cell_code=e.cell_code) for e in x.extra])

    return r


def _resolve_round(scans: IScanRepository, round_id: Optional[int]) -> int:
    if round_id is not None:
        return round_id
    rnd = scans.current_round()
    if rnd is None:
        raise HTTPException(404, "没有可用的轮次")
    return rnd.round_id
