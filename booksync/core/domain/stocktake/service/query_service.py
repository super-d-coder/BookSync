# -*- coding: utf-8 -*-
"""只读查询：把库里的东西组装成"界面要看的形状"。

它不做判断、不写数据、不改状态。所有 SQL 在仓库层，这里只做组装。
"""
from typing import Optional, Tuple

from ..adapter.port import ILocationRepository, IScanRepository
from ..model.entity import Cell
from ..model.enums import ActionType
from ..model.view import RoundView, ScanDetailView, ScanStats, ScanView


class QueryService:
    def __init__(self, scans: IScanRepository, locations: ILocationRepository):
        self.scans = scans
        self.locations = locations

    # ── 列表 ────────────────────────────────────────────────

    def list_scans(self, round_id: Optional[int] = None, status: Optional[str] = None,
                   page: int = 1, page_size: int = 50) -> Tuple[Tuple[ScanView, ...], int]:
        page = max(1, int(page))
        page_size = max(1, min(500, int(page_size)))
        scans, total = self.scans.list_scans(
            round_id=round_id, status=status,
            limit=page_size, offset=(page - 1) * page_size)
        ids = [s.scan_id for s in scans if s.scan_id is not None]
        stats = self.scans.stats_of_many(ids)
        reviewed = self.scans.reviewed_scan_ids(ids)
        cells = self._cells_of(scans)
        views = tuple(
            ScanView(scan=s,
                     stats=self._stats(stats.get(s.scan_id or 0)),
                     cell=cells.get(s.cell_id) if s.cell_id else None,
                     reviewed=(s.scan_id in reviewed))
            for s in scans)
        return views, total

    # ── 详情 ────────────────────────────────────────────────

    def scan_detail(self, scan_id: int) -> Optional[ScanDetailView]:
        scan = self.scans.get(scan_id)
        if scan is None:
            return None
        readings = self.scans.observations_of(scan_id)
        cell = self.locations.cell_by_id(scan.cell_id) if scan.cell_id else None
        stats = ScanStats(
            total=len(readings),
            with_call_no=sum(1 for o in readings if o.cls_raw),
            complete=sum(1 for o in readings if o.is_complete))

        acts = self.scans.actions_of_scan(scan_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        valid = [a for a in acts
                 if a.type is not ActionType.REVOKE and a.action_id not in revoked]
        by_obs = {a.obs_id: a.type.value for a in valid if a.obs_id is not None}
        reviewed = any(a.obs_id is None for a in valid)

        return ScanDetailView(scan=scan, stats=stats, cell=cell, readings=readings,
                              reviewed=reviewed, action_types=by_obs)

    # ── 轮次 ────────────────────────────────────────────────

    def list_rounds(self) -> Tuple[RoundView, ...]:
        """管理端左栏：每个轮次 + 它读到几格。"""
        total = self.locations.count_cells()
        return tuple(
            RoundView(round=r, done_cells=self.scans.done_cells(r.round_id),
                      total_cells=total)
            for r in self.scans.list_rounds())

    # ── 按格位查 ────────────────────────────────────────────

    def cell_now(self, code: str, round_id: Optional[int] = None) -> Optional[ScanDetailView]:
        """这一格现在读到什么（本轮最新的那次 done）。

        没有就返回 None —— 调用方要区分"这格没拍"和"这格拍坏了"，
        后者是 rejected 的 scan，要另外查。
        """
        cell = self.locations.cell_by_code(code.strip().upper())
        if cell is None:
            return None
        rnd_id = round_id
        if rnd_id is None:
            rnd = self.scans.current_round()
            if rnd is None:
                return None
            rnd_id = rnd.round_id
        scan = self.scans.latest_done_of_cell(rnd_id, cell.cell_id)
        if scan is None or scan.scan_id is None:
            return None
        return self.scan_detail(scan.scan_id)

    # ── 进度 ────────────────────────────────────────────────

    def progress(self, round_id: int) -> dict:
        """分母是格位总数（6417），分子是本轮 done 的格数。
        注意：一个格重拍多次只算一格 —— 库里部分唯一索引保证同轮同格只有一条 done。"""
        counts = self.scans.status_counts(round_id)
        return {
            "total_cells": self.locations.count_cells(),
            "books_read": self.scans.books_read(round_id),
            "done": counts.get("done", 0),
            "queued": counts.get("queued", 0),
            "running": counts.get("running", 0),
            "rejected": counts.get("rejected", 0),
            "failed": counts.get("failed", 0),
            "superseded": counts.get("superseded", 0),
        }

    # ── 内部 ────────────────────────────────────────────────

    @staticmethod
    def _stats(t: Optional[tuple]) -> ScanStats:
        if not t:
            return ScanStats(total=0, with_call_no=0, complete=0)
        return ScanStats(total=t[0], with_call_no=t[1], complete=t[2])

    def _cells_of(self, scans) -> dict:
        out = {}
        for cid in {s.cell_id for s in scans if s.cell_id}:
            cell: Optional[Cell] = self.locations.cell_by_id(cid)
            if cell is not None:
                out[cid] = cell
        return out
