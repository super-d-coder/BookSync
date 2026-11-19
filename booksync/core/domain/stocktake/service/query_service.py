# -*- coding: utf-8 -*-
"""只读查询：把库里的东西组装成"界面要看的形状"。

它不做判断、不写数据、不改状态。所有 SQL 在仓库层，这里只做组装。
"""
import logging
from typing import Optional, Tuple

from ..adapter.port import (ILocationRepository, IScanRepository,
                            ITitleLookupPort)
from ..model.entity import Cell
from ..model.enums import ActionType
from ..model.noise import is_noise
from ..model.view import (CellRowView, CellSuggestion, GridView, RoundView,
                          ScanDetailView,
                          ScanStats, ScanView)
from ....types.exception import NotFoundError

log = logging.getLogger(__name__)


def cell_state(s) -> str:
    """一格的状态。只有三段判据：拍没拍、拍得行不行、书处理完没。

    「已处理」必须是**人有格级结论**（`confirm` 看完 / `empty` 空架），
    而且**没有读不全还没人管的**（n_pending）。

    ⚠ 标了「读不出」**不算遗留疑点** —— 人已经给出结论（攒到去架子清单，
    第 3 趟去架子前一次看完）。第 2 趟的"看完"不能被它挡住，否则一格永远绿不了。

    ⚠ 注意 `n_done` 里包含"默认就对"的书（读全了、没人动过）——
    这是整套系统的前提：馆员不是逐本核对，只看疑点。
    但格子的绿**不由书的进度推导**，必须人给一次格级结论。

    反过来必须强制回退：确认过之后又冒出疑点（改回/补录），立刻退回「待处理」。
    这条是单向的：疑点清空了**也不会自动变绿**，仍然要人再点一次。
    """
    # 正在识别的格先报"识别中"：人刚拍完，最想看到的是这个。
    if s.scan_status in ("queued", "running"):
        return "processing"
    # 空架结论优先于"拍得行不行"：人眼看过架子、确认没书，这一格就有结论了。
    # 后来的失败拍摄（rejected/failed）不推翻它 —— 照片只是一次尝试，
    # 结论是关于这一格的事实。注意 cell_empty 在仓储层已经排除了"有 done 拍摄"的格。
    if s.cell_empty and s.n_pending == 0:
        return "processed"
    if s.scan_status is None:
        return "unshot"
    if s.scan_status in ("rejected", "failed"):
        return "error"
    if s.cell_confirmed and s.n_pending == 0:
        return "processed"
    return "pending"


class QueryService:
    def __init__(self, scans: IScanRepository, locations: ILocationRepository,
                 titles: Optional[ITitleLookupPort] = None,
                 cell_infer=None):
        self.scans = scans
        self.locations = locations
        self.titles = titles
        # 可选：只用来在详情页给"这一格可能是别的格"的建议（只提示，不改数据）。
        # 没装 / 区间表缺了它自己会退化（guess 永远认不出，不影响任何既有功能）。
        self.cell_infer = cell_infer

    def _suggest_cell(self, scan, cell):
        """反推的"这一格可能是别的格"建议 —— **只提示，绝不改数据**。

        2026-11-09 起反推降级为报警器：区间表是快照、会过期，
        没有资格自动改格号。但它是唯一能发现"人忘了看层板条码"的东西，
        所以留一条提示，人点一下才真的改。

        门槛刻意定得比 `CellGuess.confident` 更严（后者 60% 就可以下结论）：
          · 票率 ≥ 80%（少数几本读错不该带偏整格）
          · 有号本数 ≥ 5（样本太少凭什么报警）
          · **当前格 fit ≤ 0.01** —— 这一条最关键：如果当前格还有书落在本格区间里，
            说明更可能是**区间表过期**，而不是人选错。那种情况不提示，
            否则整段漂移时会满屏红点（主人 2026-11-09 明确反对）。
        """
        if self.cell_infer is None or scan is None or scan.cell_id is None:
            return None
        if scan.scan_id is None or not cell or not scan.cell_code:
            return None
        side = f"{cell.stack_no}{cell.side_code}"
        guess = self.cell_infer.guess_for_scan(scan.scan_id, side)
        if not guess.confident or not guess.cell_code:
            return None
        if guess.cell_code.upper() == scan.cell_code.upper():
            return None
        if guess.total < 5 or guess.votes < guess.total * 0.8:
            return None
        fit_cur = self.cell_infer.fit(scan.scan_id, scan.cell_code, side)
        if fit_cur > 0.01:
            return None
        fit_new = self.cell_infer.fit(scan.scan_id, guess.cell_code, side)
        return CellSuggestion(cell_code=guess.cell_code, votes=guess.votes,
                              total=guess.total, fit_current=fit_cur,
                              fit_suggested=fit_new)

    def field_checks(self, round_id: int, side: Optional[str] = None,
                     page: int = 1, page_size: int = 30, include_resolved: bool = False) -> dict:
        if not any(r.round_id == round_id for r in self.scans.list_rounds()):
            raise NotFoundError(f"round_id={round_id} 不存在")
        side = side.strip().upper() if side else None
        if side:
            self._find_side(side)
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        rows = self.scans.field_candidates(round_id, side)
        pending = sum(r['action_type'] == 'unreadable' for r in rows)
        items = [r for r in rows if include_resolved or r['action_type'] == 'unreadable']
        start = (page - 1) * page_size
        return dict(round_id=round_id, total=len(items), pending=pending,
                    page=page, page_size=page_size, items=items[start:start + page_size])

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

    def scan_detail(self, scan_id: int,
                    extra_empty: bool = False) -> Optional[ScanDetailView]:
        """一次拍摄的详情。

        `extra_empty`：这一格还有一条"没拍就置空"的整格结论（scan_id 为空
        的那条 action）。只有 `cell_now` 会传 True —— `/scans/{id}` 是"看这一次
        拍摄"，不该把另一条记录的结论算进来。
        """
        scan = self.scans.get(scan_id)
        if scan is None:
            return None
        raw = self.scans.observations_of(scan_id)
        cell = self.locations.cell_by_id(scan.cell_id) if scan.cell_id else None

        acts = self.scans.actions_of_scan(scan_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        valid = [a for a in acts
                 if a.type is not ActionType.REVOKE and a.action_id not in revoked]
        # dict 按 action_id 升序覆盖：后写的赢（仓储按 action_id 返回）
        by_obs = {a.obs_id: a for a in valid if a.obs_id is not None}
        corrections = {a.obs_id: a.corrected_call_no for a in valid
                       if a.obs_id is not None
                       and a.type in (ActionType.CORRECT, ActionType.WRONG_SHELF)
                       and a.corrected_call_no}
        reviewed = any(a.obs_id is None for a in valid)
        # 「置空」要在详情里说清楚，不能让人靠"0 本 + 已处理"去猜：
        # 0 本也可能是拍糊了还没人管（那时是 pending，不是 processed）。
        emptied = any(a.obs_id is None and a.type is ActionType.EMPTY for a in valid)

        # 「人判这条读数不成立」的（`actions.type='deleted'`，2026-11-16）：
        # 记录留在库里、不进本数、默认不进界面 —— 和 noise 一样"藏起来不删掉"，
        # 区别是**这个是人判的、可撤销**（追加一条 revoke 就回到列表里）。
        deleted = tuple(o for o in raw
                        if by_obs.get(o.obs_id)
                        and by_obs[o.obs_id].type is ActionType.DELETED)
        deleted_ids = {o.obs_id for o in deleted}
        rest = tuple(o for o in raw if o.obs_id not in deleted_ids)

        # 「不是书、也什么都没读到」的读数不进界面、不进本数（数据仍在库里）。
        # 人碰过的不藏 —— by_obs 里有它就说明有人认为那里真有本书。
        readings = tuple(o for o in rest if not is_noise(o, handled=o.obs_id in by_obs))
        noise_count = len(rest) - len(readings)

        stats = ScanStats(
            total=len(readings),
            with_call_no=sum(1 for o in readings if o.cls_raw),
            complete=sum(1 for o in readings if o.is_complete))

        return ScanDetailView(scan=scan, stats=stats, cell=cell, readings=readings,
                              reviewed=reviewed, action_types=by_obs,
                              corrections=corrections,
                              cell_empty=(emptied or extra_empty),
                              noise_count=noise_count,
                              deleted=deleted,
                              cell_suggestion=self._suggest_cell(scan, cell))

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
        """这一格现在是什么样。

        三种情况：
          · 有当前拍摄 → 那一次的详情（**新拍的 queued/running 优先**，
            见 `repo.current_scan_of_cell`）
          · 一次都没拍 → 返回一个 scan 为 None 的视图（不是 None！）——
            人要点进去才能判断"这架确实没书"，返回 None 会让页面只剩一句 404
          · 格位码不存在 → None（调用方给 404）

        没拍过但已经置空的格，`cell_empty=True`，页面据此显示"已标为空架"。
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

        # 没拍就下的空架结论：只在这一格没有 done 拍摄时算数（有了真实读数就作废）
        has_done = self.scans.latest_done_of_cell(rnd_id, cell.cell_id) is not None
        empty_no_scan = (not has_done) and self._has_empty_without_scan(rnd_id, cell.cell_id)

        scan = self.scans.current_scan_of_cell(rnd_id, cell.cell_id)
        if scan is None or scan.scan_id is None:
            # 一拍都没拍。仍然要给页面一个完整形状 —— 否则"空格子"永远进不去。
            return ScanDetailView(
                scan=None, stats=ScanStats(total=0, with_call_no=0, complete=0),
                cell=cell, readings=(), reviewed=False,
                cell_empty=empty_no_scan)
        return self.scan_detail(scan.scan_id, extra_empty=empty_no_scan)

    def _has_empty_without_scan(self, round_id: int, cell_id: int) -> bool:
        """这一格这一轮有没有"没拍就置空"的有效结论（未被撤销）。"""
        acts = self.scans.actions_of_cell(cell_id, round_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        return any(a.type is ActionType.EMPTY and a.obs_id is None and a.scan_id is None
                   and a.action_id not in revoked for a in acts)

    # ── 网格（管理端主视图）─────────────────────────────────

    def grid(self, round_id: int, side_code: str, state: str = "all",
             q: str = "", sort: str = "asc") -> GridView:
        """一个面的全部格 + 状态。管理端那一屏就是它。

        `stats` 恒为**全量**：点一个筛选标签，其他标签的计数不能跟着变，
        否则人就没法判断"还剩多少活"。
        """
        info = self._find_side(side_code)
        snaps = self.scans.cells_of_side(round_id, info.stack_no, info.side)
        rows = tuple(CellRowView(
            code=s.code, col_no=s.col_no, row_no=s.row_no, state=cell_state(s),
            scan_id=s.scan_id, captured_at=s.captured_at,
            capture_count=s.capture_count, book_count=s.n_books,
            done_count=s.n_done, pending_count=s.n_pending,
            unreadable_count=s.n_unreadable, cell_empty=s.cell_empty) for s in snaps)

        stats = {
            "cells_total": len(rows),
            "cells_unshot": sum(1 for r in rows if r.state == "unshot"),
            "cells_processing": sum(1 for r in rows if r.state == "processing"),
            "cells_pending": sum(1 for r in rows if r.state == "pending"),
            "cells_processed": sum(1 for r in rows if r.state == "processed"),
            "cells_error": sum(1 for r in rows if r.state == "error"),
            # 空格是 processed 的子集：确认过"这格确实没书"。
            # 单独给一个数，是为了能一眼看出"这一面有几个格子是空的"（对账时要解释得清）。
            "cells_empty": sum(1 for r in rows if r.cell_empty),
            "books_total": sum(r.book_count for r in rows),
            "books_processed": sum(r.done_count for r in rows),
        }

        hit = rows
        if state and state != "all":
            hit = tuple(r for r in hit if r.state == state)
        kw = (q or "").strip().upper()
        if kw:
            # 只按格位码搜。按索书号 / 书名搜要再读一遍一面的读数，
            # 而那个能力在 /sides/{code} 的对账里，别在这个接口里重做一遍。
            hit = tuple(r for r in hit if kw in r.code.upper())
        if sort == "desc":
            hit = tuple(reversed(hit))
        return GridView(round_id=round_id, side_code=info.side_code,
                        stats=stats, cells=hit)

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

    # ── 导出 ────────────────────────────────────────────────

    def export_rows(self, round_id: int,
                    side_code: Optional[str] = None) -> list:
        """识别清单：一本一行，给 CSV 导出。

        **复本不去重**：同一格两本 `I247.57/Z318` 就是两本书，去掉一本，
        人拿着表去架子上核对就会以为少了一本。

        **同一格的多次拍摄只出一份**（取最近一次 done 的那份）——
        这条在仓库层用 SQL 保证，见 `export_readings`。

        **检测到书脊但一个字没读出来的不进清单**（仓库层过滤）：那种行
        只有面/格/序号，看起来就是空行，人也没法核对。

        书名的两个来源，按可信度依次取：
          ① 引擎从书脊带读到的原文（`title_raw`）；
          ② 引擎没读到 → 拿索书号去馆藏清单反查（`ITitleLookupPort`）。
             查不到、或一号多名（多卷书没读出卷次）**一律留空**，不猜 ——
             宁可让人去架子看一眼，也不要给一个错书名。

        `seq` 是格内序号（按 x 从左到右），不是全表行号 —— 现场是"这一格
        第 3 本"，不是"第 1287 行"。
        """
        raw = self.scans.export_readings(round_id, side_code)
        out, last_cell, seq = [], None, 0
        for r in raw:
            code = str(r["cell_code"])
            if code != last_cell:
                last_cell, seq = code, 0
            seq += 1
            cls = (r.get("cls_raw") or "").strip()
            cut = (r.get("cutter_raw") or "").strip()
            vol = (r.get("volume_raw") or "").strip()
            title = (r.get("title_raw") or "").strip() or self._title_for(cls, cut, vol)
            out.append({
                "side_code": str(r["side_code"]),
                "cell_code": code,
                "col": int(r["col_no"]), "row": int(r["row_no"]), "seq": seq,
                "call_no": f"{cls}/{cut}" if cut else cls,
                "cls": cls, "cutter": cut,
                "volume": vol,
                "title": title,
                "source": str(r.get("source") or "ocr"),
                "scan_status": str(r.get("scan_status") or "done"),
                "corrected": (r.get("corrected") or "").strip(),
                "action": str(r.get("act_type") or ""),
                "scan_id": int(r["scan_id"]),
                "captured_at": str(r.get("captured_at") or ""),
                "operator": str(r.get("operator") or ""),
            })
        return out

    def _title_for(self, cls: str, cutter: str, volume: str) -> str:
        """引擎没读到书名时，用馆藏清单按索书号反查。

        三种情况返回空：没有清单、号不全（缺分类号或种次号 —— 只凭分类号
        查出来的是碰运气）、一号多名（多卷书没读卷次）。
        清单读不了（文件缺列 / 环境没装 calamine）时只报一次日志，之后照常跑，
        不能让一个书名把整个导出搞挂。
        """
        if not self.titles or not cls or not cutter:
            return ""
        try:
            return (self.titles.title_of_parts(cls, cutter, volume) or "").strip()
        except Exception:                     # noqa: BLE001
            log.warning("题名反查不可用，书名留空（清单文件或依赖有问题）",
                        exc_info=True)
            self.titles = None
            return ""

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

    def _find_side(self, code: str):
        want = (code or "").strip().upper()
        for info in self.locations.list_sides():
            if info.side_code == want:
                return info
        raise NotFoundError(f"没有 {code} 这个面（应形如 34B）")
