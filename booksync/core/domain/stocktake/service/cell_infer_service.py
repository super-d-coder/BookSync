# -*- coding: utf-8 -*-
"""拿一格读到的一串索书号，反推它最可能在哪一格。

场景（2026-11-05 现场）：I 类书架**全部没贴一维码**，格号本来只能手输。
馆方的「格级首尾索书号」表给了每格的首尾号，于是"读完这一格"就能
反过来定位格号 —— 人不用再打 `25A-2-3` 这七个字符。

一条不能破的规矩
----------------
**只在「面」内反推。** 全馆 6417 格一起找，一个号会命中十几个格
（不同面的号段相同），实测 0/6；限定面内 5/6（96%~100%）。
调用方必须给 `side_code`，接口签名就不留"全馆查"的口子。

这条链**只产生"建议"**，不直接改数据：认对了由调用方决定要不要采信，
认不出来也必须能退回手输。识别读错一个字就会把格推错，而"格推错"
比"格没填"更糟 —— 读数会落到别人的格子里，且没人会再检查。
"""
from collections import Counter
from typing import Sequence

from ..adapter.port import ICellRangePort, IScanRepository
from ..model.callno import in_range
from ..model.cellguess import CellGuess


class CellInferService:
    def __init__(self, ranges: ICellRangePort, scans: IScanRepository):
        self.ranges = ranges
        self.scans = scans

    # ── 主入口 ──

    def infer(self, side_code: str, call_nos: Sequence[str]) -> CellGuess:
        """一串索书号 → 最可能的格。`call_nos` 里空串/残号请调用方先滤掉。"""
        cells = self.ranges.ranges_of_side(side_code)
        calls = [c for c in call_nos if c]
        if not cells or not calls:
            return CellGuess(total=len(calls))

        votes: Counter = Counter()
        for call_no in calls:
            for code, (lo, hi) in cells.items():
                if in_range(call_no, lo, hi):
                    votes[code] += 1
        if not votes:
            return CellGuess(total=len(calls))

        top = tuple(votes.most_common(3))
        best, n = top[0]
        return CellGuess(cell_code=best, votes=n, total=len(calls), candidates=top)

    def fit(self, scan_id: int, cell_code: str, side_code: str) -> float:
        """这条拍摄的读数**有多大比例落在这一个格**的区间里（0~1）。

        和 `infer` 的区别：`infer` 回答"它最像哪一格"；这个回答"它像不像**这一格**"。
        用在两个格抢同一个位置的时候 —— 谁的读数更贴合这条区间，谁留下。
        只算分类号+种次号都读到的书，残号在相邻格之间重复太多，没有区分度。
        """
        cells = self.ranges.ranges_of_side(side_code)
        rng = cells.get(str(cell_code or "").strip().upper())
        if not rng:
            return 0.0
        lo, hi = rng
        obs = self.scans.observations_of(scan_id)
        calls = [f"{o.cls_raw}/{o.cutter_raw}"
                 for o in obs if o.source == "ocr" and o.cls_raw and o.cutter_raw]
        if not calls:
            return 0.0
        hit = sum(1 for c in calls if in_range(c, lo, hi))
        return hit / len(calls)

    def guess_for_scan(self, scan_id: int, side_code: str) -> CellGuess:
        """直接拿一次拍摄的读数去推。

        只用 `source='ocr'` 的读数：补录的书是人加的，不能拿来当"识别认格"的证据
        （否则人补一本就能把格推到别处去）。
        """
        obs = self.scans.observations_of(scan_id)
        calls = [f"{o.cls_raw}/{o.cutter_raw}"
                 for o in obs if o.source == "ocr" and o.cls_raw and o.cutter_raw]
        return self.infer(side_code, calls)
