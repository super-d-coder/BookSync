# -*- coding: utf-8 -*-
"""条码宽度**不再拒收**（2026-11-16 定）。

背景：原来"码宽 < 200px"直接打回，理由是"码太窄 = 字也一定看不清"。
2026-11-09 馆方把条码统一换成小码，这个推断就反了：
  · 码宽测的是**视野宽度**，不是字的大小；
  · 书多的格子必须退远才拍得全，码必然小（书数中位 28 本）；
  · 实测：167px 的图 34 本全读对、197px 的 31 本全读对 —— 全被这条规则白拒。

这份测试钉住两件事，防止有人"好心"把它加回来：
1. 码宽 167px 的图 → **照收**（queued），格号照样绑上；
2. 但"根本没读到码"仍然要拒（NO_BARCODE）—— 那是身份问题，不是质量问题。

跑法：`python tests/test_narrow_barcode.py`（内存库，不加载模型）
"""
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.domain.stocktake.model.entity import ScanStatus          # noqa: E402
from booksync.core.domain.stocktake.model.enums import RejectCode          # noqa: E402
from booksync.core.domain.stocktake.model.valobj import BarcodeHit, SubmitPolicy  # noqa: E402
from booksync.core.domain.stocktake.service.scan_service import ScanService  # noqa: E402
from booksync.core.infrastructure.db.connection import init_schema, LockedConnection  # noqa: E402
from booksync.core.infrastructure.storage.repo import (
    LocalFileStorage, SqliteLocationRepository, SqliteScanRepository)        # noqa: E402


class FixedBarcode:
    """返回固定的一批码（宽度由测试指定）。"""

    def __init__(self, hits):
        self.hits = tuple(hits)

    def read(self, image):
        return self.hits


def _service(tmp: Path, hits):
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.executescript("""
      INSERT INTO floors(floor) VALUES(4);
      INSERT INTO stacks(stack_id,stack_no,floor) VALUES(1,23,4);
      INSERT INTO sides(side_id,stack_id,code) VALUES(1,1,'A');
      INSERT INTO cells(cell_id,side_id,col_no,row_no,code) VALUES(1,1,3,3,'23A-3-3');
    """)
    conn.commit()
    return ScanService(
        files=LocalFileStorage(tmp),
        locations=SqliteLocationRepository(conn),
        scans=SqliteScanRepository(conn),
        barcode=FixedBarcode(hits),
        policy=SubmitPolicy(min_barcode_px=200.0),   # 阈值照旧，只是不再用来拒收
    )


def test_narrow_code_is_accepted():
    with tempfile.TemporaryDirectory() as td:
        svc = _service(Path(td), [BarcodeHit(text="23A-3-3", width=167.0, x=100, y=900)])
        scan = svc.submit(b"photo", side_code="23A")
        assert scan.status is ScanStatus.QUEUED, f"167px 的码被拒了：{scan.reject_reasons}"
        assert scan.cell_code == "23A-3-3"
        assert scan.cell_id == 1, "格号解出来了却没绑上"
        assert not scan.reject_reasons, scan.reject_reasons


def test_tiny_code_still_accepted():
    """连 120px 也收（实测边界是"解码能不能成"，不是宽度门槛）。

    真正解不出来的情况走下面那条 NO_BARCODE，不会走到这里。
    """
    with tempfile.TemporaryDirectory() as td:
        svc = _service(Path(td), [BarcodeHit(text="23A-3-3", width=120.0, x=100, y=900)])
        scan = svc.submit(b"photo", side_code="23A")
        assert scan.status is ScanStatus.QUEUED
        assert scan.cell_code == "23A-3-3"


def test_no_code_still_rejected():
    """没读到码 ≠ 码太窄：没有身份，仍然要拒（这条不能一起放松）。"""
    with tempfile.TemporaryDirectory() as td:
        svc = _service(Path(td), [])
        scan = svc.submit(b"photo", side_code="23A")
        assert scan.status is ScanStatus.REJECTED
        assert scan.reject_reasons[0].code is RejectCode.NO_BARCODE
        assert scan.cell_id is None


def main():
    test_narrow_code_is_accepted()
    test_tiny_code_still_accepted()
    test_no_code_still_rejected()


if __name__ == "__main__":
    main()
    print("OK · 条码宽度不再拒收（窄码照收、无码仍拒）")
