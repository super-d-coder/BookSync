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

from ..adapter.port import IFileStoragePort, IRecognizerPort, IScanRepository
from ..model.entity import Observation, Scan
from ..model.enums import ScanStatus
from ....types.constants import now_iso


class ReadingService:
    def __init__(self, files: IFileStoragePort,
                 scans: IScanRepository,
                 recognizer: IRecognizerPort):
        self.files = files
        self.scans = scans
        self.recognizer = recognizer

    def process(self, scan_id: int) -> Scan:
        scan = self.scans.get(scan_id)
        if scan is None:
            raise LookupError(f"scan_id={scan_id} 不存在")
        if scan.status not in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            raise ValueError(f"scan_id={scan_id} 当前状态是 {scan.status.value}，不该再读")

        self.scans.mark_running(scan_id, now_iso())
        try:
            image = self.files.read(scan.image_path)
            cell = self.recognizer.recognize(image)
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

    @staticmethod
    def _to_observations(scan_id: int, cell) -> Tuple[Observation, ...]:
        obs = [
            Observation(
                obs_id=None, scan_id=scan_id, x=b.x,
                cls_raw=b.cls, cls_conf=b.cls_conf,
                cutter_raw=b.cutter, cutter_conf=b.cutter_conf,
                title_raw=b.title, alternatives=b.alternatives,
            ) for b in cell.books
        ]
        for t in cell.orphans:
            obs.append(Observation(
                obs_id=None, scan_id=scan_id, x=t.x,
                cls_raw=None, cutter_raw=None, title_raw=t.text,
            ))
        obs.sort(key=lambda o: o.x)
        return tuple(obs)
