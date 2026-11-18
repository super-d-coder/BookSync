# -*- coding: utf-8 -*-
"""复核页「看不清 · 待核查」补录的回归检查（2026-11-07 加）。

背景：复核页自由放大后仍看不清书标时，人只补**本数**、号留给第二趟现场核查。
这条链路有两个容易回归的点，都在这份里钉住：

1. **空号的补录不能被当碎片滤掉**。碎片（`source='ocr'` 且没有号）不该进表格，
   但人补的（`source='manual'`）必须进 —— 否则本数加了、列表里没有，
   补了个看不见的书，导出清单也捞不到它。
2. **CSV 导出要带着它**。旧规则"一个字都没读出来的不出"是按机器读数写的；
   人确认过"这有一本书"的不该被同一条规则滤掉。

跑法：`python tests/test_manual_unknown_book.py`（隔离内存库，不碰现场数据、不加载模型）
"""
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.db.connection import init_schema, LockedConnection
from booksync.core.infrastructure.storage.repo import (
    SqliteScanRepository, SqliteLocationRepository, LocalFileStorage)
from booksync.core.domain.stocktake.service.scan_service import ScanService
from booksync.core.domain.stocktake.service.query_service import QueryService
from booksync.core.domain.stocktake.service.action_service import ActionService
from booksync.core.domain.stocktake.service.manual_book_service import ManualBookService
from booksync.core.domain.stocktake.model.entity import Observation
from booksync.core.domain.stocktake.model.enums import ActionType


class NoBarcode:
    hits = ()
    def read(self, image):
        return self.hits


class NoTitles:
    def title_of(self, call_no, volume=None):
        return ""


def _conn():
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.executescript("""
      INSERT INTO floors(floor) VALUES(4);
      INSERT INTO stacks(stack_id,stack_no,floor) VALUES(1,25,4);
      INSERT INTO sides(side_id,stack_id,code) VALUES(1,1,'A');
      INSERT INTO cells(cell_id,side_id,col_no,row_no,code) VALUES(1,1,2,3,'25A-2-3');
    """)
    conn.commit()
    return conn


def test_unknown_book_flow():
    conn = _conn()
    scans = SqliteScanRepository(conn)
    locations = SqliteLocationRepository(conn)
    with tempfile.TemporaryDirectory() as tmp:
        svc = ScanService(LocalFileStorage(Path(tmp)), locations, scans, NoBarcode())
        s = svc.submit(b"photo", manual_code="25a-2-3")
        # 两本读全 + 一段 OCR 碎片（cls_raw 为空 → orphan）
        scans.finish(s.scan_id, [
            Observation(None, s.scan_id, 20, "I247.57", cutter_raw="Z877", title_raw="测试一"),
            Observation(None, s.scan_id, 100, None, cutter_raw=None, title_raw="园水"),
            Observation(None, s.scan_id, 200, "I247.57", cutter_raw="Z900", title_raw="测试三"),
        ], 800)
        obs = scans.observations_of(s.scan_id)
        first, frag, last = obs[0].obs_id, obs[1].obs_id, obs[2].obs_id

        actions = ActionService(scans)
        manual = ManualBookService(scans, NoTitles(), actions)
        query = QueryService(scans, locations)

        # ① 插在第一本之后（位置有意义：漏读的书在架上是夹在中间的）
        oid = manual.add_unknown(s.scan_id, "复核", after_obs_id=first)
        row = conn.execute("SELECT cls_raw, cutter_raw, source, x FROM observations"
                           " WHERE obs_id=?", (oid,)).fetchone()
        assert row["cls_raw"] is None and row["cutter_raw"] is None
        assert row["source"] == "manual"
        assert 20 < row["x"] < 200, row["x"]

        # ② 处置 = unreadable（不是 correct：这条没有号）
        act = conn.execute("SELECT type FROM actions WHERE obs_id=?", (oid,)).fetchone()
        assert act["type"] == ActionType.UNREADABLE.value

        # ③ 详情里 orphan=True 但 source=manual；前端按 source 分流，
        #    所以"碎片不进表格"和"补录必须进表格"可以同时成立
        v = query.scan_detail(s.scan_id)
        target = [o for o in v.readings if o.obs_id == oid][0]
        assert target.cls_raw is None
        assert v.action_types[oid].type == ActionType.UNREADABLE

        kept = [o for o in v.readings
                if o.cls_raw is not None or o.source == "manual"]
        assert oid in {o.obs_id for o in kept}, "补录的空号行被当碎片滤掉了"
        assert frag not in {o.obs_id for o in kept}, "OCR 碎片混进了表格"
        assert last in {o.obs_id for o in kept}

        # ④ CSV 导出保留这一行（旧规则会按"没有任何号"滤掉）
        scan = scans.get(s.scan_id)
        exp = query.export_rows(scan.round_id, "25A")
        assert len(exp) == 3, exp
        man = [r for r in exp if r["source"] == "manual"]
        assert len(man) == 1 and man[0]["call_no"] == ""
        assert man[0]["action"] == "unreadable"

        # ⑤ 删除是**软删**（2026-11-16 改）：读数一行都不动，只追加一条 deleted 处置。
        #    理由：删错了要能撤销，撤销的前提是记录还在（主人："可能有误删"）。
        manual.remove(s.scan_id, oid, "复核")
        assert conn.execute("SELECT 1 FROM observations WHERE obs_id=?", (oid,)).fetchone() \
            is not None, "软删不该物理删掉读数"
        last_type = conn.execute(
            "SELECT type FROM actions WHERE obs_id=? ORDER BY action_id DESC LIMIT 1",
            (oid,)).fetchone()["type"]
        assert last_type == ActionType.DELETED.value

        # 软删之后：不进本数、不进详情、不进导出
        v2 = query.scan_detail(s.scan_id)
        assert oid not in {o.obs_id for o in v2.readings}, "已删除的读数还留在列表里"
        assert oid in {o.obs_id for o in v2.deleted}, "已删除的读数没有进 deleted"
        assert v2.stats.total == 3, v2.stats          # 原 4 条（3 读到 + 1 补录），删掉 1 条
        assert v2.deleted_count == 1
        exp2 = query.export_rows(scan.round_id, "25A")
        assert len(exp2) == 2, exp2                     # 补录那行被标删后不再导出
        assert not [r for r in exp2 if r["source"] == "manual"], "已删除的还导出了"

        # ⑥ 撤销 = 再追加一条 revoke，读数原样回来
        acts = conn.execute("SELECT action_id FROM actions WHERE obs_id=? AND type='deleted'",
                            (oid,)).fetchone()
        actions.revoke(s.scan_id, int(acts["action_id"]), "复核")
        v3 = query.scan_detail(s.scan_id)
        assert oid in {o.obs_id for o in v3.readings}, "撤销之后没有回到列表"
        assert v3.stats.total == 4

        # ⑦ 回归：正常补录（有号）仍是 correct
        oid2 = manual.add(s.scan_id, "I247.57/Z901", "复核", after_obs_id=last)
        a2 = conn.execute("SELECT type FROM actions WHERE obs_id=?", (oid2,)).fetchone()
        assert a2["type"] == ActionType.CORRECT.value


def main():
    tests = [test_unknown_book_flow]
    for t in tests:
        t()
        print("  ✓", t.__name__)
    print("OK · %d 条「看不清 · 待核查」补录规则通过" % len(tests))


if __name__ == "__main__":
    main()
