# -*- coding: utf-8 -*-
"""提交一张照片：存图 → 解条码 → 校验 → 建记录。

这一层**不跑识别**，所以能做到亚秒级返回。
馆员拍完当场就要知道"这张能不能用"，等 8 秒是他不会等的。

验收标准：这个文件里没有一行 SQL、没有一行文件读写、没有一行 OCR。
"""
import hashlib
import logging
import re
from dataclasses import replace
from typing import Optional, Sequence, Tuple

from ..adapter.port import (IBarcodeReaderPort, IFileStoragePort,
                            ILocationRepository, IScanRepository)
from ..model.entity import Cell, RejectReason, Scan
from ..model.enums import RejectCode, ScanStatus
from ..model.valobj import BarcodeHit, SubmitPolicy
from ....types.constants import now_iso
from ....types.exception import DuplicateImageError, InvalidInputError, NotFoundError

log = logging.getLogger("booksync.scan")

CELL_CODE_RE = re.compile(r"^\d{1,3}[A-Z]-\d{1,2}-\d{1,2}$")
"""格位码形态：34B-5-2。层板上可能还贴着 ISBN 之类的码，靠这个筛。"""

DEFAULT_ROUND_NAME = "图书馆清点"

MERGE_RATIO = 0.6
"""判定"两张拍的是同一格"的重合门槛。

分母取两边**较小**的那个集合：两次裁框不同，一次可能多读到一本边上的书，
用大的当分母会把"同一格"误判成"不同格"，然后白白进一个异常。

60% 是保守取值：真同一格通常 80%+（同一个人重拍）或 95%+（两人拍同一格，
只是读到/没读到的差别）；不同格之间，因为号段常常相邻，重合一般 < 30%。
"""


class ScanService:
    def __init__(self,
                 files: IFileStoragePort,
                 locations: ILocationRepository,
                 scans: IScanRepository,
                 barcode: IBarcodeReaderPort,
                 policy: SubmitPolicy = SubmitPolicy(),
                 round_name: str = DEFAULT_ROUND_NAME,
                 cell_infer=None):
        self.files = files
        self.locations = locations
        self.scans = scans
        self.barcode = barcode
        self.policy = policy
        self.round_name = round_name
        # 判定"两条读数谁更贴合这一格"用；没装配时退化成"旧的赢"
        self.cell_infer = cell_infer

    # ── 提交 ────────────────────────────────────────────────

    def submit(self, image: bytes, operator: Optional[str] = None,
               manual_code: Optional[str] = None,
               side_code: Optional[str] = None) -> Scan:
        """存图 + 校验 + 建记录。不管能不能用，**都会入库**——
        被拒的图要留下来统计打回率，不然永远不知道是谁拍糊了。

        `side_code`（如 `25A`）= 界面顶部选的那个面。**这不是装饰**：
        I 类没贴条码，格号全靠"面 + 格号"给，所以必须在这里挡一次
        "格号不属于这个面"。只靠前端的下拉是挡不住的 —— 手打、脚本、
        旧页面都能绕过去，而绑错的后果是读数落到别人的格子里。
        """
        manual = None
        code = (manual_code or "").strip().upper()
        if code:
            manual = self.locations.cell_by_code(code)
            if manual is None:
                raise InvalidInputError(f"系统里没有这一格：{code}（应形如 34B-5-2）")
        rel = self.files.save(image)
        sha = hashlib.sha256(image).hexdigest()
        round_id = self._ensure_round()

        dup = self.scans.find_by_sha(round_id, sha)
        if dup and dup.scan_id is not None:
            # 2026-11-09：**作废且没有任何读数**的那条不占位。
            # `WORSE_RETAKE` 作废的拍摄读数根本没落库，却占着
            # UNIQUE(round_id, image_sha256) —— 同一张图再传就永远 409，
            # 人没法重试（25A-6-2 实测踩到）。有读数的作废记录仍然挡（那还是证据）。
            if not (dup.status is ScanStatus.SUPERSEDED
                    and self.scans.purge_void(dup.scan_id)):
                raise DuplicateImageError(dup.scan_id)

        codes = self._cell_codes(self.barcode.read(image))
        reasons: Tuple[RejectReason, ...] = ()
        cell: Optional[Cell] = None
        cell_code: Optional[str] = None

        if not codes and manual is not None:
            cell = manual
            cell_code = manual.code
        elif not codes:
            reasons = (RejectReason(
                RejectCode.NO_BARCODE,
                "没读到层板上的格位条码。请重拍，让条码在画面里、且尽量大。"),)
        elif len(codes) > 1 and self.policy.require_single_code:
            names = "、".join(c.text for c in codes)
            reasons = (RejectReason(
                RejectCode.MULTI_BARCODE,
                f"画面里读到 {len(codes)} 个格位码（{names}），无法确定拍的是哪一格。"
                "请只拍一格。"),)
        else:
            main = max(codes, key=lambda c: c.width)   # 多个时取最清楚的
            cell_code = main.text
            # 码宽**不再否决上传**（2026-11-16 主人定）。
            # 它测的是"视野有多宽"，不是"字有多清楚"：书多的格子必须退远才拍得全，
            # 码必然变小，但书脊照样够读 —— 实测 167px 的图 34 本全读对、
            # 197px 的 31 本全读对，全被这条规则白拒了。
            # 真读不清会表现为"读不全"，那有复核页兜着；拒收的代价是整张白拍 + 重跑一趟。
            # 所以只留一条日志（给以后调参留数据），照常绑格、照常识别。
            if main.width < self.policy.min_barcode_px:
                log.warning("窄码已收下 %s：码宽 %.0fpx（历史安全值 %.0fpx，2026-11-16 起不再拒收）",
                            main.text, main.width, self.policy.min_barcode_px)
            cell = self.locations.cell_by_code(main.text)
            if cell is None:
                reasons = (RejectReason(
                    RejectCode.CELL_NOT_FOUND,
                    f"解出了格位码 {main.text}，但系统里没有这一格。"),)

        if manual is not None and cell is not None and manual.cell_id != cell.cell_id:
            reasons = (RejectReason(
                RejectCode.MULTI_BARCODE,
                f"图中条码 {cell.code} 与手填 {manual.code} 不一致；默认采用图中码，请确认或选手填码。"),)

        # 格号必须属于界面选的那个面。不满足时**直接拒收、不入库** ——
        # 这不是"图拍得不好"（那要留证据统计打回率），是"请求参数自相矛盾"，
        # 存下来也没有任何意义。I 类没条码，这一道是格号唯一的硬约束。
        side = (side_code or "").strip().upper()
        if side and cell_code and cell_code.split("-", 1)[0] != side:
            raise InvalidInputError(
                f"这张照片的格号是 {cell_code}，但当前选的是 {side} 面 —— 面选错了。"
                f"换成 {cell_code.split('-', 1)[0]} 面，或点那一面里正确的格。")

        status = ScanStatus.REJECTED if reasons else ScanStatus.QUEUED
        scan = Scan(
            scan_id=None, round_id=round_id,
            cell_id=cell.cell_id if cell else None,
            cell_code=cell_code, image_path=rel, image_sha256=sha,
            captured_at=now_iso(), status=status, operator=operator,
            reject_reasons=reasons,
        )
        new_id = self.scans.create(scan)
        return replace(scan, scan_id=new_id)

    # ── 补救：手输格位码 ────────────────────────────────────

    def rescue_with_code(self, scan_id: int, cell_code: str) -> Scan:
        """被拒的图可以手输格位码救回。**只接受 cells 表里已有的码** ——
        条码只会解出已存在的格位，不存在"发现新格位"这条路径。

        只救 `rejected`：对已经识别完的那条再调一次，会让 worker 重读一遍、
        把当前结果覆盖掉 —— 那不是"救回"，是"悄悄重跑"。
        """
        code = cell_code.strip().upper()
        if not CELL_CODE_RE.match(code):
            raise InvalidInputError(f"格位码格式不对：{cell_code}（应形如 34B-5-2）")
        cell = self.locations.cell_by_code(code)
        if cell is None:
            raise NotFoundError(f"系统里没有 {code} 这一格")
        old = self.scans.get(scan_id)
        if old is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")
        if not old.is_rejected:
            raise InvalidInputError(
                f"scan_id={scan_id} 当前状态是 {old.status.value}，只有被拒的才能手输救回")

        # 分成两种 rejected，处理完全相反：
        #   · 没读过（拍糊、没码）→ 补格号后**重跑识别**；
        #   · 已读过（CELL_CONFLICT，格号有争议）→ 读数已经在了，只是不知道算哪一格，
        #     再跑一遍纯属浪费，而且结果一样。直接改绑 + 恢复 done。
        if self.scans.observations_of(scan_id):
            other = self.scans.current_scan_of_cell(old.round_id, cell.cell_id)
            if other is not None and other.scan_id != scan_id:
                raise InvalidInputError(
                    f"{code} 这一格已经有拍摄了（scan {other.scan_id}）—— "
                    "同一格只能留一条。要么挑另一格，要么先处理那一格。")
            self.scans.rebind_cell(scan_id, cell.cell_id)
            self.scans.set_done(scan_id)
        else:
            self.scans.requeue(scan_id, cell.cell_id)

        got = self.scans.get(scan_id)
        if got is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")
        return replace(got, cell_code=code)

    # ── 改正：把已经读过的拍摄挪到另一格 ──────────────────

    def rebind_cell(self, scan_id: int, cell_code: str) -> Scan:
        """把一条拍摄改绑到另一格。**用于"识别结果说明它不是这一格"**。

        为什么需要它（2026-11-05）：I 类书架全部没贴一维码，拍摄页只能先按
        "面内顺序"猜一个格号；识别读出来的索书号才是真凭据。猜错了不改，
        这一格的读数就落在别人头上 —— 比"格号空着"更糟，因为没人会再查。

        四道门，缺一不可：
          1. 正在识别的不许改 —— worker 可能正在写，改了会和它抢；
          2. 原格已经有整格结论（看完 / 空架）→ 不许改，先撤销。
             那条结论是针对原格的，拍摄一走它就悬空，等于悄悄丢了一个事实；
          3. 目标格已经有拍摄 → 不许改。同轮同格只许一条 done，
             硬塞会被数据库拒；让人先处理那一格，别把两条读数混在一起；
          4. 目标格必须真实存在（cells 是全集，查不到就是码写错了）。

        读数（observations）和处置（actions）都只挂 scan，所以自动跟着走 ——
        不动它们是对的：书确实被读到过，换个格不改变这件事。
        """
        code = (cell_code or "").strip().upper()
        if not CELL_CODE_RE.match(code):
            raise InvalidInputError(f"格位码格式不对：{cell_code}（应形如 34B-5-2）")
        cell = self.locations.cell_by_code(code)
        if cell is None:
            raise NotFoundError(f"系统里没有 {code} 这一格")

        old = self.scans.get(scan_id)
        if old is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")
        if old.cell_id == cell.cell_id:
            return old
        if old.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            raise InvalidInputError(
                f"这条还在识别（{old.status.value}），读完再改格号")
        if old.cell_id is not None:
            concl = self.scans.cell_conclusion(old.round_id, old.cell_id)
            if concl:
                raise InvalidInputError(
                    f"{old.cell_code or '原格'} 已经有整格结论（"
                    f"{'看完了' if concl == 'confirm' else '标成空架'}）。"
                    "先撤销那条结论，再把这本挪走 —— 否则结论会落在空格上。")
        other = self.scans.current_scan_of_cell(old.round_id, cell.cell_id)
        # 只有 done / 正在跑的才算"占位"：rejected 的（比如上一次冲突）不挡路，
        # 否则"把旧的踢去异常、新的顶上来"这一步会被自己刚标的那条挡住。
        occupied = other is not None and other.scan_id != scan_id and \
            other.status in (ScanStatus.DONE, ScanStatus.QUEUED, ScanStatus.RUNNING)
        if occupied:
            # 目标格已经有拍摄。**先别急着拒**：先看两张拍的是不是同一摞书。
            # 现场真实情况有三种，处理完全不同：
            #   ① 两人拍了同一格（或自己重拍）→ 内容重合 → 新的作废，留旧的；
            #   ② 人拍错了格，系统纠正到正确格，但正确格早有人拍过 → 内容不重合，
            #      这是**两个不同的格子抢一个位置**，必须人来判，不能自动选一个；
            #   ③ 系统纠正错了 → 同上，也要人判。
            # 以前一律报"这一格已经有拍摄了"，人看完只会放弃 —— 数据就卡在那里。
            rate = self._overlap(scan_id, other.scan_id)
            if rate >= MERGE_RATIO:
                # 内容重合 = 同一格被拍了两次。**不再默认旧的赢**（主人 2026-11-09）：
                # "第二次读出来的读数更多，就应该替代掉第一次 —— 漏读是最严重的情况。"
                q_new, q_old = self._quality(scan_id), self._quality(other.scan_id)
                if q_new > q_old:
                    old_reason = RejectReason(
                        RejectCode.MERGED,
                        f"{code} 这一格刚拍过，两边读到的书重合 {rate:.0%}。"
                        f"新的这张读得更全（{q_new[0]} 本 vs {q_old[0]} 本），已顶上来；"
                        f"这是原来那张（scan {other.scan_id}），读数保留、暂不参与对账。")
                    self.scans.supersede(other.scan_id, (old_reason,))
                    self.scans.rebind_cell(scan_id, cell.cell_id)
                    got = self.scans.get(scan_id)
                    if got is None:
                        raise NotFoundError(f"scan_id={scan_id} 换位后查不到")
                    return replace(got, cell_code=code)

                reason = RejectReason(
                    RejectCode.MERGED,
                    f"{code} 这一格刚拍过，两边读到的书重合 {rate:.0%}。"
                    f"原来那张读得更全（{q_old[0]} 本 vs {q_new[0]} 本），"
                    f"这一张不再计入（保留 scan {other.scan_id}）。")
                self.scans.supersede(scan_id, (reason,))
                got = self.scans.get(scan_id)
                if got is None:
                    raise NotFoundError(f"scan_id={scan_id} 作废后查不到")
                return replace(got, reject_reasons=(reason,))

            # 内容不同 = 两张在抢同一个位置。**别默认旧的赢** —— 比一比谁更贴合
            # 这一格的区间（负责人 2026-11-05："比较谁更符合这个格子，
            # 不符合的一方进异常"）。旧的可能本来就是上一张拍错的。
            fit_new, fit_old = self._fit_both(scan_id, other.scan_id, code)
            if (fit_new is not None and fit_new >= 0.6
                    and fit_new > (fit_old or 0) + 0.15
                    and not self.scans.actions_of_scan(other.scan_id)):
                # 新的明显更贴合，而且旧的还没被人复核过（复核过就不能自动作废）
                old_reason = RejectReason(
                    RejectCode.CELL_CONFLICT,
                    f"{code} 这一格被两张拍摄抢着：新的一张 {fit_new:.0%} 的书落在本格区间，"
                    f"原来那张只有 {(fit_old or 0):.0%} —— 新的更符合，已顶上来。"
                    f"这是原来那张（scan {other.scan_id}），读数保留、暂不参与对账。")
                self.scans.reject_conflict(other.scan_id, (old_reason,))
                self.scans.rebind_cell(scan_id, cell.cell_id)
                got = self.scans.get(scan_id)
                if got is None:
                    raise NotFoundError(f"scan_id={scan_id} 换位后查不到")
                return replace(got, cell_code=code)

            reason = RejectReason(
                RejectCode.CELL_CONFLICT,
                f"系统认为这张属于 {code}，但 {code} 已经拍过（scan {other.scan_id}），"
                + (f"两者落在本格区间的比例是 {fit_new:.0%} / {(fit_old or 0):.0%}，"
                   if fit_new is not None else "两者落在本格区间的比例比不出来，")
                + "分不出谁更符合 —— 至少有一张绑错了格。"
                "这张已暂存为「异常」，读数保留、暂不参与对账；"
                "请在管理端给它指定正确格号。")
            self.scans.reject_conflict(scan_id, (reason,))
            got = self.scans.get(scan_id)
            if got is None:
                raise NotFoundError(f"scan_id={scan_id} 标异常后查不到")
            return replace(got, reject_reasons=(reason,))

        self.scans.rebind_cell(scan_id, cell.cell_id)
        got = self.scans.get(scan_id)
        if got is None:
            raise NotFoundError(f"scan_id={scan_id} 改动后查不到")
        return replace(got, cell_code=code)

    # ── 内部 ────────────────────────────────────────────────

    def _fit_both(self, scan_id: int, other_id: int, cell_code: str):
        """两条拍摄各自"有多贴合这一格"（0~1）。没装反推服务时返回 (None, None)。"""
        if self.cell_infer is None:
            return (None, None)
        side = str(cell_code).split("-", 1)[0]
        try:
            return (self.cell_infer.fit(scan_id, cell_code, side),
                    self.cell_infer.fit(other_id, cell_code, side))
        except Exception:                    # noqa: BLE001 - 比不出来就当分不清
            return (None, None)

    def _quality(self, scan_id: int) -> tuple:
        """一条拍摄的"质量"，同格撞车时判谁留（主人 2026-11-09 定）。

        先比 **读数条数**：漏读比错读严重 —— 少读一本，对账就报一次缺失，
        而且没人分得清是"没读到"还是"本来就没有"；
        条数一样，再比 **待处理数**（缺分类号或种次号的条数），越少越好。

        只算 `source='ocr'`：补录是人后加的，不是这次识别的成绩，
        否则"补得多"反而能赢过"读得好"的那一张。
        """
        obs = [o for o in self.scans.observations_of(scan_id) if o.source == "ocr"]
        n = len(obs)
        todo = sum(1 for o in obs if not (o.cls_raw and o.cutter_raw))
        return (n, -todo)

    def _overlap(self, scan_id: int, other_id: int) -> float:
        """两条拍摄读到的索书号重合度（0~1），用来判断是不是同一格。

        只算「分类号 + 种次号都读到」的书：残号（只有分类号的）在相邻格之间
        大量重复（同一批 `I247.59` 会跨好几格），拿它比会把两个不同的格判成一样。
        """
        def calls(sid: int) -> set:
            return {(o.cls_raw, o.cutter_raw)
                    for o in self.scans.observations_of(sid)
                    if o.cls_raw and o.cutter_raw}

        a, b = calls(scan_id), calls(other_id)
        if not a or not b:
            return 0.0
        return len(a & b) / min(len(a), len(b))

    def _ensure_round(self) -> int:
        rnd = self.scans.current_round()
        if rnd is not None:
            return rnd.round_id
        return self.scans.open_round(self.round_name, now_iso())

    @staticmethod
    def _cell_codes(hits: Sequence[BarcodeHit]) -> Tuple[BarcodeHit, ...]:
        """只留形如 34B-5-2 的码。**不保证顺序** —— 调用方按 width 取最清楚的那个，
        不要依赖命中顺序（层板上还可能贴 ISBN 之类的码，靠这个正则筛掉）。"""
        return tuple(h for h in hits if CELL_CODE_RE.match(h.text.strip().upper()))
