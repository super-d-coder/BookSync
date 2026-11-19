# -*- coding: utf-8 -*-
"""扫描相关的 HTTP 端点。只做三件事：收请求、调服务、包响应。

**这里没有业务规则**：能不能用、该不该拒，全在 scan_service 里。
"""
from typing import Optional

import logging

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response

from ...api.schemas import (CellSuggestionOut, FragmentOut, ManualBookIn, ManualBookOut,
                            ReadingOut, RejectReasonOut, RescueIn, ScanDetailOut,
                            ScanListOut, ScanOut, SubmitOut)
from ...domain.stocktake.adapter.port import (IFileStoragePort,
                                              ILocationRepository,
                                              ITitleLookupPort)
from ...domain.stocktake.model.title_text import split_call
from ...domain.stocktake.model.view import ScanDetailView, ScanView
from ...domain.stocktake.service.query_service import QueryService
from ...domain.stocktake.service.manual_book_service import ManualBookService
from ...domain.stocktake.service.scan_service import ScanService
from ...types.exception import (DuplicateImageError, InvalidInputError,
                                NotFoundError)


def _out(v: ScanView) -> ScanOut:
    s = v.scan
    return ScanOut(
        scan_id=s.scan_id or 0,
        cell_code=s.cell_code,
        cell_path=v.cell.human_path() if v.cell else None,
        status=s.status.value,
        captured_at=s.captured_at,
        operator=s.operator,
        elapsed_ms=s.elapsed_ms,
        n_readings=v.stats.total,
        n_with_call_no=v.stats.with_call_no,
        n_complete=v.stats.complete,
        reviewed=v.reviewed,
        reasons=[RejectReasonOut(code=r.code.value, message=r.message)
                 for r in s.reject_reasons],
        image_url=f"/api/v1/scans/{s.scan_id}/image",
    )


def detail_out(v: ScanDetailView,
               titles: Optional[ITitleLookupPort] = None) -> ScanDetailOut:
    # 没拍过的格：没有 scan，但页面照样要能打开（人要看一眼才知道是不是空的）。
    # 这里给一个完整的空形状，`status='unshot'` + 可选的 `cell_empty`。
    if v.scan is None:
        cell = v.cell
        return ScanDetailOut(
            scan_id=None,
            cell_code=cell.code if cell else None,
            cell_path=cell.human_path() if cell else None,
            status="unshot",
            captured_at=None,
            image_url=None,
            n_readings=0, n_with_call_no=0, n_complete=0,
            reviewed=False,
            cell_empty=v.cell_empty,
            hidden_noise=0,
            readings=[])

    # 复用列表的序列化，但必须把 reviewed 一起带上 —— 漏传过一次，
    # 现象是"列表里显示已处理、点进去还说未处理"。
    base = _out(ScanView(scan=v.scan, stats=v.stats, cell=v.cell,
                         reviewed=v.reviewed)).model_dump()

    readings = []
    # 标了「已删除」的读数**照样返回**，只是 `action_type='deleted'`、不进本数。
    # 为什么不藏起来（2026-11-16 主人定）：删除是软删，记录还在库里；
    # 界面要把这一行留着、画成灰的「已删除」，人才能看见"我删过它"、也才能撤销。
    # 藏起来 = 看起来像被物理删了，反而吓人（当天实测就是这样被误解的）。
    for o in (*v.readings, *v.deleted):
        a = v.action_types.get(o.obs_id or 0)
        # 题名反查：人改过的号优先（改号就是人确认过的正确索书号），查不到就留空。
        call_for_title = v.corrections.get(o.obs_id or 0) or o.call_no
        # 四条规则（主人 2026-11-16 定，实现见 TitleIndex.resolve）：
        #   ① 号命中（唯一题名 / 号+卷次精确）→ 直接用，**不看卷次**
        #   ② 一号多卷、没读到卷次      → 用读到的书名在该号所有卷里**推举最像的一卷**
        #   ③ 缺种次号（只有分类号）    → 用读到的书名在该分类号下所有号里推举
        #   ④ 清单里没这个号 / 没读到书名 → 不猜，交给界面说话
        cat_title: Optional[str] = None
        how = "missing"
        if titles is not None:
            cls_part, cut_part = o.cls_raw, o.cutter_raw
            if call_for_title:
                head, _, tail = call_for_title.partition("/")
                cls_part, cut_part = head or cls_part, (tail or cut_part)
            try:
                cat_title, how = titles.resolve(
                    call_no=call_for_title, cls=cls_part, cutter=cut_part,
                    volume=o.volume_raw, ocr_title=o.title_raw)
            except AttributeError:                 # 老实现没这个方法 → 退回旧口径
                cat_title = titles.title_of(call_for_title, o.volume_raw)
                how = "exact" if cat_title else "missing"
        # 需要推举却没读到书名时，把候选摆出来让人自己认（规则的兜底，不是猜）
        variants: tuple = ()
        if cat_title is None and how == "no_title" and titles is not None:
            try:
                variants = tuple(titles.variants(call_for_title) or ())
            except (AttributeError, TypeError):   # 实现没这个方法就当作没有
                variants = ()
        # `picked` / `picked_class` 是**推举**出来的：号不一定对，书名是猜的，
        # 但比空着强（主人 2026-11-16："必须推举出来一个"）。界面要能看出这个区别。
        use_catalog = cat_title is not None and how in ("exact", "picked", "picked_class")
        readings.append(ReadingOut(
            obs_id=o.obs_id or 0, x=o.x, call_no=o.call_no,
            cls=o.cls_raw, cutter=o.cutter_raw, title=o.title_raw,
            title_catalog=cat_title, title_from_catalog=use_catalog,
            title_match=how,
            title_variants=list(variants),
            source=o.source or 'ocr',
            volume=o.volume_raw,
            complete=o.is_complete, cls_conf=o.cls_conf, cutter_conf=o.cutter_conf,
            alternatives=list(o.alternatives),
            # `orphan` = "**不是一本书**，是归不到书的文字碎片" —— 前端据此把它从
            # 书列表里滤掉（`api.js` 的 `usable`）。判据必须是"有没有轮廓"，
            # **不能是"有没有分类号"**（2026-11-09 修）：
            # spine 引擎是逐本裁图读的，每一本（哪怕一个字没读到）都有自己的
            # outline 和 x，`RecognizedCell.orphans` 永远是空的；按"无号"判，
            # 会把"整本书但读不出号"的当成碎片直接从界面上抹掉 ——
            # 25A-6-2 实测：后端落了 39 条，界面只显示 37 条，人以为还在漏书。
            # 真正的碎片（real 引擎的 orphans / 老数据）没有轮廓，照样能认出来。
            orphan=(o.cls_raw is None and not o.outline),
            action_type=(a.type.value if a else None),
            # 最近一条改号优先于"最近一条处置"：改完再确认，号不能丢
            corrected_call_no=v.corrections.get(o.obs_id or 0),
            # 原图像素坐标，4 个点；没有就空数组（real 引擎 / 老数据）
            outline=[[round(x, 1), round(y, 1)] for x, y in o.outline],
            # 这本书读到的全部原文。只给人看，不参与任何判断。
            fragments=[FragmentOut(x=round(f.x, 1), text=f.text, score=round(f.score, 3))
                       for f in o.fragments],
        ))
    return ScanDetailOut(
        **base,
        reject_reasons=[RejectReasonOut(code=r.code.value, message=r.message)
                        for r in v.scan.reject_reasons],
        error=v.scan.error,
        cell_empty=v.cell_empty,
        hidden_noise=v.noise_count,
        n_deleted=v.deleted_count,
        cell_suggestion=(None if v.cell_suggestion is None else CellSuggestionOut(
            cell_code=v.cell_suggestion.cell_code,
            votes=v.cell_suggestion.votes,
            total=v.cell_suggestion.total,
            fit_current=v.cell_suggestion.fit_current,
            fit_suggested=v.cell_suggestion.fit_suggested)),
        readings=readings,
    )


def build_router(*, query: QueryService, scan_service: ScanService,
                 files: IFileStoragePort, locations: ILocationRepository,
                 titles: Optional[ITitleLookupPort] = None,
                 manual: Optional[ManualBookService] = None,
                 library=None) -> APIRouter:
    r = APIRouter(prefix="/api/v1", tags=["scans"])

    # ── 列表 ────────────────────────────────────────────────

    # ── 人工补录 / 删除 ──────────────────────────────────────
    #
    # 识别**两个方向都会错**：少读（漏掉的书）→ 补一本；
    # 多读（架子/缝隙/异物被当成书）→ 标成「已删除」（软删，可撤销）。
    # 两个方向都住在 service 里，不是靠界面把按钮藏起来。

    @r.post("/scans/{scan_id}/books", response_model=ManualBookOut,
            summary="补录一本书（识别漏读）")
    def add_book(scan_id: int, body: ManualBookIn) -> ManualBookOut:
        if manual is None:
            raise HTTPException(503, "补录功能没装配")
        try:
            if body.unknown:
                # 看不清 · 标待核查：号留空，本数照加（2026-11-07 主人定的）
                obs_id = manual.add_unknown(scan_id, body.operator,
                                            after_obs_id=body.after_obs_id)
                return ManualBookOut(obs_id=obs_id, call_no="")
            obs_id = manual.add(scan_id, body.call_no, body.operator,
                                after_obs_id=body.after_obs_id)
        except NotFoundError as e:
            raise HTTPException(404, str(e))
        except InvalidInputError as e:
            raise HTTPException(400, str(e))
        return ManualBookOut(obs_id=obs_id, call_no=body.call_no.strip().upper())

    @r.delete("/scans/{scan_id}/books/{obs_id}",
              summary="把一条读数标成「已删除」（记录保留，可撤销）")
    def delete_book(scan_id: int, obs_id: int) -> dict:
        if manual is None:
            raise HTTPException(503, "删除功能没装配")
        try:
            manual.remove(scan_id, obs_id)
        except NotFoundError as e:
            raise HTTPException(404, str(e))
        except InvalidInputError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "obs_id": obs_id}

    @r.get("/scans", response_model=ScanListOut, summary="扫描列表（一行 = 一次拍摄）")
    def list_scans(
        round_id: Optional[int] = Query(None, description="不传 = 所有轮次"),
        status: Optional[str] = Query(None, description="queued / done / rejected …"),
        page: int = Query(1, ge=1),
        page_size: int = Query(50, ge=1, le=500),
    ) -> ScanListOut:
        views, total = query.list_scans(round_id=round_id, status=status,
                                        page=page, page_size=page_size)
        return ScanListOut(items=[_out(v) for v in views],
                           total=total, page=page, page_size=page_size)

    # ── 详情 ────────────────────────────────────────────────

    @r.get("/scans/{scan_id}", response_model=ScanDetailOut,
           summary="单次拍摄详情（逐本读数 + 未归位碎片）")
    def scan_detail(scan_id: int) -> ScanDetailOut:
        v = query.scan_detail(scan_id)
        if v is None:
            raise HTTPException(404, f"scan_id={scan_id} 不存在")
        return detail_out(v, titles)

    # ── 原图 ────────────────────────────────────────────────

    @r.get("/scans/{scan_id}/image", summary="原图", response_class=Response)
    def scan_image(scan_id: int) -> Response:
        scan = query.scans.get(scan_id)
        if scan is None:
            raise HTTPException(404, f"scan_id={scan_id} 不存在")
        try:
            data = files.read(scan.image_path)
        except FileNotFoundError:
            raise HTTPException(410, "原图已丢失（image_path 指向的文件不存在）")
        suffix = scan.image_path.rsplit(".", 1)[-1].lower()
        media = {"png": "image/png", "bmp": "image/bmp"}.get(suffix, "image/jpeg")
        return Response(content=data, media_type=media,
                        headers={"Cache-Control": "public, max-age=86400"})

    # ── 提交 ────────────────────────────────────────────────

    @r.post("/scans", response_model=SubmitOut,
            summary="提交一张照片（存图 + 解条码 + 校验，不跑识别）")
    async def submit_scan(
        image: UploadFile = File(..., description="原始照片"),
        operator: Optional[str] = Form(None, description="谁拍的"),
        manual_code: Optional[str] = Form(None, description="无码时采用的格位码"),
        side_code: Optional[str] = Form(None, description="界面选的当前面（如 25A）。"
                                                          "给了就校验格号属不属于它"),
    ) -> SubmitOut:
        raw = await image.read()
        if not raw:
            raise HTTPException(400, "上传的文件是空的")
        try:
            scan = scan_service.submit(raw, operator=operator,
                                       manual_code=manual_code,
                                       side_code=side_code)
        except InvalidInputError as e:
            raise HTTPException(e.http_status, e.message)
        except DuplicateImageError as e:
            raise HTTPException(e.http_status, f"{e.message}（scan_id={e.scan_id}）")
        except Exception as e:                      # noqa: BLE001
            raise HTTPException(500, f"提交失败：{type(e).__name__}: {e}")

        cell = locations.cell_by_id(scan.cell_id) if scan.cell_id else None
        return SubmitOut(
            scan_id=scan.scan_id or 0,
            status=scan.status.value,
            cell_code=scan.cell_code,
            cell_path=cell.human_path() if cell else None,
            reasons=[RejectReasonOut(code=r.code.value, message=r.message)
                     for r in scan.reject_reasons],
            can_manual=scan.is_rejected,
        )

    # ── 手输救回 ────────────────────────────────────────────

    @r.patch("/scans/{scan_id}/cell", response_model=SubmitOut,
             summary="改这条拍摄的格号（被拒的救回 / 已读完的改绑）")
    def rescue_cell(scan_id: int, body: RescueIn) -> SubmitOut:
        """一个入口两种含义，按当前状态分流：

          · `rejected`（解不出条码被拒）→ **救回**：绑定格号后重新进队列；
          · 其它（已经读完）→ **改绑**：识别反推说它是另一格时用。

        分成两个接口也行，但前端只有一个"改格号"按钮 —— 让人先判断
        "这张是被拒的还是读过的"是多余的负担，状态机本来就该自己分流。
        """
        old = scan_service.scans.get(scan_id)
        if old is None:
            raise HTTPException(404, f"scan_id={scan_id} 不存在")
        try:
            if old.is_rejected:
                scan = scan_service.rescue_with_code(scan_id, body.cell_code)
            else:
                scan = scan_service.rebind_cell(scan_id, body.cell_code)
        except NotFoundError as e:
            raise HTTPException(e.http_status, e.message)
        except InvalidInputError as e:
            raise HTTPException(e.http_status, e.message)
        # 标准图库跟着改：改绑走了的旧格要删文件（**只在它本来是 done 时删** ——
        # 被拒的拍摄从来没往图库里放过东西，删了就是误删别人的图），
        # 新格如果是 done 就写进去。图库是派生目录，失败只记日志，不影响接口返回。
        if library is not None:
            try:
                if old.status.value == "done" and old.cell_code and \
                        old.cell_code.strip().upper() != (scan.cell_code or "").strip().upper():
                    library.drop(old.cell_code)
                library.sync_scan(scan)
            except Exception as e:                # noqa: BLE001
                logging.getLogger("booksync.library").warning(
                    "图库同步失败（不影响改格）scan=%s：%s", scan_id, e)
        cell = locations.cell_by_id(scan.cell_id) if scan.cell_id else None
        return SubmitOut(
            scan_id=scan.scan_id or 0, status=scan.status.value,
            cell_code=scan.cell_code,
            cell_path=cell.human_path() if cell else None,
            reasons=[], can_manual=False)

    return r
