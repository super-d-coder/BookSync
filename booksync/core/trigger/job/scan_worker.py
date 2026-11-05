# -*- coding: utf-8 -*-
"""后台识别队列。

一条纪律：**单线程**。GPU 只有一个，并发跑只会互相拖慢，还会把显存占满。

为什么要常驻而不是"夜里跑一次"
------------------------------
6417 格 × 10 秒 ≈ 18 小时。馆员一天拍几百格，当天清空只需一两个小时。
所以正确的做法是**边拍边追**，而不是攒着等夜里 —— 攒着跑不完，而且第二天早上
看到的是前天的数据。
"""
import logging
import threading
import time
from typing import Optional

from ...domain.stocktake.adapter.port import IScanRepository
from ...domain.stocktake.service.reading_service import ReadingService
from ...types.constants import now_iso

log = logging.getLogger("booksync.worker")

STALE_SECONDS = 600
"""running 超过这么久没动静，判定 worker 崩了，回收成 queued。"""

IDLE_SLEEP = 1.0
"""队列空时睡多久。1 秒足够灵敏，又不至于空转烧 CPU。"""


class ScanWorker:
    def __init__(self, scans: IScanRepository, reading: ReadingService,
                 stale_seconds: int = STALE_SECONDS,
                 idle_sleep: float = IDLE_SLEEP):
        self.scans = scans
        self.reading = reading
        self.stale_seconds = stale_seconds
        self.idle_sleep = idle_sleep
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    # ── 单步 ──

    def process_one(self) -> bool:
        """领一条、读一条。返回 False 表示队列空了。"""
        scan = self.scans.claim_next(now_iso())
        if scan is None or scan.scan_id is None:
            return False
        try:
            self.reading.process(scan.scan_id)
        except Exception as e:                    # noqa: BLE001
            # reading_service 已经把失败写进 scans.error，这里只记日志，不让循环退出
            log.warning("scan %s 处理失败：%s", scan.scan_id, e)
        return True

    def reclaim_stale(self) -> int:
        cutoff = _shift(now_iso(), -self.stale_seconds)
        n = self.scans.reclaim_stale(cutoff)
        if n:
            log.warning("回收了 %d 条卡在 running 的任务", n)
        return n

    # ── 循环 ──

    def run_forever(self) -> None:
        # 进程刚起来 = 上一个 worker 已经死了，把卡在 running 的全捡回来。
        # 不能用 reclaim_stale：它只回收 10 分钟前的，断电重启那条要干等 10 分钟
        # （现场表现为"一直识别中，怎么重拍都不动"）。
        n = self.scans.reclaim_all_running()
        if n:
            log.warning("启动时回收了 %d 条上次没跑完的任务", n)
        self.reclaim_stale()
        log.info("worker 启动")
        n_idle = 0
        while not self._stop.is_set():
            try:
                if self.process_one():
                    n_idle = 0
                    continue
                # 只在空闲时偶尔查一次超时：繁忙时空转的 UPDATE 是浪费，
                # 而任务卡死恰恰发生在"一直有活干"的长跑里 —— 10 分钟查一次足够。
                n_idle += 1
                if n_idle >= 30:
                    n_idle = 0
                    self.reclaim_stale()
            except Exception as e:                # noqa: BLE001
                log.exception("worker 主循环异常：%s", e)
            self._stop.wait(self.idle_sleep)
        log.info("worker 停止")


def _shift(iso: str, seconds: int) -> str:
    from datetime import datetime, timedelta
    t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S") + timedelta(seconds=seconds)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def start_background(scans: IScanRepository, reading: ReadingService) -> ScanWorker:
    """起一个守护线程。进程退出时自动结束，不用管。"""
    w = ScanWorker(scans, reading)
    t = threading.Thread(target=w.run_forever, name="booksync-worker", daemon=True)
    t.start()
    return w
