# -*- coding: utf-8 -*-
"""提交一张照片：存图 → 解条码 → 校验 → 建记录。

这一层**不跑识别**，所以能做到亚秒级返回。
馆员拍完当场就要知道"这张能不能用"，等 8 秒是他不会等的。

验收标准：这个文件里没有一行 SQL、没有一行文件读写、没有一行 OCR。
"""
import hashlib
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

CELL_CODE_RE = re.compile(r"^\d{1,3}[A-Z]-\d{1,2}-\d{1,2}$")
"""格位码形态：34B-5-2。层板上可能还贴着 ISBN 之类的码，靠这个筛。"""

DEFAULT_ROUND_NAME = "图书馆清点"


class ScanService:
    def __init__(self,
                 files: IFileStoragePort,
                 locations: ILocationRepository,
                 scans: IScanRepository,
                 barcode: IBarcodeReaderPort,
                 policy: SubmitPolicy = SubmitPolicy(),
                 round_name: str = DEFAULT_ROUND_NAME):
        self.files = files
        self.locations = locations
        self.scans = scans
        self.barcode = barcode
        self.policy = policy
        self.round_name = round_name

    # ── 提交 ────────────────────────────────────────────────

    def submit(self, image: bytes, operator: Optional[str] = None,
               manual_code: Optional[str] = None) -> Scan:
        """存图 + 校验 + 建记录。不管能不能用，**都会入库**——
        被拒的图要留下来统计打回率，不然永远不知道是谁拍糊了。"""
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
            if main.width < self.policy.min_barcode_px:
                reasons = (RejectReason(
                    RejectCode.BARCODE_TOO_SMALL,
                    f"条码只有 {main.width:.0f}px 宽（需要 ≥ {self.policy.min_barcode_px:.0f}px）。"
                    "请靠近一点重拍。"),)
            else:
                cell = self.locations.cell_by_code(main.text)
                if cell is None:
                    reasons = (RejectReason(
                        RejectCode.CELL_NOT_FOUND,
                        f"解出了格位码 {main.text}，但系统里没有这一格。"),)

        if manual is not None and cell is not None and manual.cell_id != cell.cell_id:
            reasons = (RejectReason(
                RejectCode.MULTI_BARCODE,
                f"图中条码 {cell.code} 与手填 {manual.code} 不一致；默认采用图中码，请确认或选手填码。"),)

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
        self.scans.requeue(scan_id, cell.cell_id)
        got = self.scans.get(scan_id)
        if got is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")
        return replace(got, cell_code=code)

    # ── 内部 ────────────────────────────────────────────────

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
