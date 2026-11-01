# -*- coding: utf-8 -*-
"""把一次拍摄读成 observations。

这一层不碰 HTTP、不碰文件、不碰数据库细节，只负责：
    取图 → 交给识别端口 → 把结果翻译成"读数" → 让仓库落库

关于 orphans 的落法（重要）
--------------------------
引擎会说"这里有一段文字，但我不知道它属于哪本书"（实测：
`M549` 和 `JOOT.3L` 分别成立、拼不到一起）。这类文字**不能扔** ——
扔了就变成"这本书凭空消失"，对账时会误报成丢书。

但它也不该伪装成一本书。所以约定：**orphans 落成一条 cls_raw 为空、
title_raw 为那段原文的读数**。含义是"这里确有一本书，但它的索书号没读出来"。
于是 observations 的条数 = 这一格肉眼能看到的书本数，不多不少。
"""
from typing import Optional, Tuple

from ..adapter.port import (ICatalogPort, IFileStoragePort, ILocationRepository,
                            IRecognizerPort, IScanRepository)
from ..model.entity import Observation, Scan
from ..model.enums import ScanStatus
from ....types.constants import now_iso

# 馆方现状（HANDOFF §1 已核实）：4 楼 I 类在 20~33 架，J 类 34 架起。
# 清单缺失时按这个推主类字母；清单有的面以清单为准。
STACK_RANGE_BY_CLASS = (("I", range(20, 34)),)
DEFAULT_MAIN_CLASS = "J"


def main_class_for_side(stack_no: Optional[int],
                        catalog_call_nos=None) -> str:
    """这一面该按哪个主类字母读。优先级：馆方清单 > 架号段 > 默认 J。"""
    if catalog_call_nos:
        votes = {}
        for cn in catalog_call_nos:
            ch = cn[:1]
            if ch.isalpha():
                votes[ch] = votes.get(ch, 0) + 1
        if votes:
            return max(votes.items(), key=lambda kv: kv[1])[0]
    if stack_no is not None:
        for letter, rng in STACK_RANGE_BY_CLASS:
            if stack_no in rng:
                return letter
    return DEFAULT_MAIN_CLASS


class ReadingService:
    def __init__(self, files: IFileStoragePort,
                 scans: IScanRepository,
                 recognizer: IRecognizerPort,
                 locations: Optional[ILocationRepository] = None,
                 catalog: Optional[ICatalogPort] = None):
        self.files = files
        self.scans = scans
        self.recognizer = recognizer
        self.locations = locations
        self.catalog = catalog

    def process(self, scan_id: int) -> Scan:
        scan = self.scans.get(scan_id)
        if scan is None:
            raise LookupError(f"scan_id={scan_id} 不存在")
        if scan.status not in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            raise ValueError(f"scan_id={scan_id} 当前状态是 {scan.status.value}，不该再读")

        self.scans.mark_running(scan_id, now_iso())
        try:
            image = self.files.read(scan.image_path)
            cell = self.recognizer.recognize(
                image, main_class=self._main_class_for(scan))
            observations = self._to_observations(scan_id, cell)
            self.scans.finish(scan_id, observations, cell.elapsed_ms)
        except Exception as e:                    # noqa: BLE001
            # 读不动（引擎崩了、模型没装）归 failed；"读出来是空的"不是失败，
            # 那属于正常结果，books 为空也要落 done。
            self.scans.fail(scan_id, f"{type(e).__name__}: {e}")
            raise

        got = self.scans.get(scan_id)
        if got is None:
            raise LookupError(f"scan_id={scan_id} 落库后查不到")
        return got

    def _main_class_for(self, scan: Scan) -> str:
        """这一格所在面的主类字母。清单说了算，清单缺了按架号段，兜底 J。"""
        if self.locations is None or scan.cell_id is None:
            return DEFAULT_MAIN_CLASS
        cell = self.locations.cell_by_id(scan.cell_id)
        if cell is None:
            return DEFAULT_MAIN_CLASS
        side_code = f"{cell.stack_no}{cell.side_code}"
        cat = self.catalog.side(side_code) if self.catalog is not None else None
        return main_class_for_side(cell.stack_no,
                                   cat.call_nos if cat is not None else None)

    @staticmethod
    def _to_observations(scan_id: int, cell) -> Tuple[Observation, ...]:
        obs = [
            Observation(
                obs_id=None, scan_id=scan_id, x=b.x,
                cls_raw=b.cls, cls_conf=b.cls_conf,
                cutter_raw=b.cutter, cutter_conf=b.cutter_conf,
                volume_raw=b.volume,
                title_raw=b.title, alternatives=b.alternatives,
                # 四边形只有 spine 给得出；real 引擎这里是空元组，照原样落库
                outline=b.outline,
            ) for b in cell.books
        ]
        for t in cell.orphans:
            obs.append(Observation(
                obs_id=None, scan_id=scan_id, x=t.x,
                cls_raw=None, cutter_raw=None, title_raw=t.text,
            ))
        obs.sort(key=lambda o: o.x)
        return tuple(obs)
