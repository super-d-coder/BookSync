# -*- coding: utf-8 -*-
"""「读到的文字必须能传到人眼前」的回归检查（2026-11-07 加）。

背景：`23B-10-2` 有五本书，种次号被 OCR 读成 `JOOOL`/`JOOOB`（真值 `J000L`/`J000B`，
置信度 0.87~0.98，三次重试一致）。`RecognizedBook.fragments` 里明明有，
但 `Observation` 没有这个字段 → 落库时整个丢掉 → 接口不返回 → 界面显示"读不出"。
人看到的是"系统没看见"，事实是"看见了没告诉他"。

这份钉住三段：
1. `fragments` 能完整落库、读回（含 x / text / score）；
2. 老数据（NULL）和坏 JSON 都降级成空元组，**不许让整次查询炸掉**；
3. 空的原文字段存成 NULL 而不是 `[]`（省得前端判两种空）。

跑法：`python tests/test_observation_fragments.py`（隔离内存库，不加载模型）
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.domain.stocktake.model.entity import Observation
from booksync.core.domain.stocktake.model.valobj import SeenText
from booksync.core.infrastructure.db.connection import LockedConnection, init_schema
from booksync.core.infrastructure.storage.repo import SqliteScanRepository


def _conn():
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.executescript("""
      INSERT INTO floors(floor) VALUES(4);
      INSERT INTO stacks(stack_id,stack_no,floor) VALUES(1,23,4);
      INSERT INTO sides(side_id,stack_id,code) VALUES(1,1,'B');
      INSERT INTO cells(cell_id,side_id,col_no,row_no,code) VALUES(1,1,10,2,'23B-10-2');
      INSERT INTO rounds(round_id,name,status,started_at)
        VALUES(1,'测试轮','open','2026-11-07T00:00:00');
      INSERT INTO scans(scan_id,round_id,cell_id,captured_at,image_path,image_sha256,status)
        VALUES(1,1,1,'2026-11-07T19:11:44','x.jpg','sha-1','running');
    """)
    conn.commit()
    return conn


def test_fragments_roundtrip():
    conn = _conn()
    repo = SqliteScanRepository(conn)
    # 真实形状：这本书分类号读到了，种次号被读成 JOOOL（真值 J000L）
    repo.finish(1, [
        Observation(None, 1, 2027.2, "I247.57", cutter_raw=None,
                    volume_raw="(2)",
                    fragments=(SeenText(2027.2, "JOOOL", 0.983),
                               SeenText(2027.2, "(2)", 1.0),
                               SeenText(2027.2, "1247.57", 1.0))),
    ], 15000)

    back = repo.observations_of(1)
    assert len(back) == 1
    o = back[0]
    assert o.cls_raw == "I247.57" and o.cutter_raw is None
    texts = [f.text for f in o.fragments]
    assert texts == ["JOOOL", "(2)", "1247.57"], texts
    assert o.fragments[0].score == 0.983
    assert o.fragments[0].x == 2027.2

    # 落库形态：JSON 数组，不是 Python repr
    raw = conn.execute("SELECT fragments FROM observations WHERE scan_id=1").fetchone()[0]
    assert json.loads(raw)[0] == [2027.2, "JOOOL", 0.983], raw


def test_empty_is_null():
    conn = _conn()
    repo = SqliteScanRepository(conn)
    repo.finish(1, [
        Observation(None, 1, 10.0, "I247.57", cutter_raw="H958"),
    ], 100)
    raw = conn.execute("SELECT fragments FROM observations WHERE scan_id=1").fetchone()[0]
    assert raw is None, "空 fragments 应存 NULL，别存 []（前端要判两种空）"
    assert repo.observations_of(1)[0].fragments == ()


def test_bad_data_degrades():
    conn = _conn()
    repo = SqliteScanRepository(conn)
    repo.finish(1, [
        Observation(None, 1, 10.0, "I247.57", fragments=(SeenText(10.0, "JOOOL", 0.9),)),
        Observation(None, 1, 20.0, "I247.57", fragments=(SeenText(20.0, "JOOOB", 0.9),)),
        Observation(None, 1, 30.0, "I247.57", fragments=(SeenText(30.0, "JOOOH", 0.9),)),
    ], 100)
    ids = [o.obs_id for o in repo.observations_of(1)]
    # 三种坏法：NULL、非法 JSON、结构不对（不是数组的数组）
    conn.execute("UPDATE observations SET fragments=NULL WHERE obs_id=?", (ids[0],))
    conn.execute("UPDATE observations SET fragments='{坏掉的' WHERE obs_id=?", (ids[1],))
    conn.execute("UPDATE observations SET fragments='[1,2,3]' WHERE obs_id=?", (ids[2],))
    conn.commit()
    back = repo.observations_of(1)
    assert [o.fragments for o in back] == [(), (), ()], [o.fragments for o in back]


def test_migration_adds_column():
    """老库（没有 fragments 列）跑 init_schema 要能自动补上，而且可重复执行。"""
    conn = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
      CREATE TABLE observations (
        obs_id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL, x REAL NOT NULL,
        cls_raw TEXT, cls_conf REAL, cutter_raw TEXT, cutter_conf REAL,
        title_raw TEXT, alternatives TEXT, outline TEXT, source TEXT NOT NULL DEFAULT 'ocr'
      );
    """)
    conn.commit()
    init_schema(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(observations)")]
    assert "fragments" in cols, cols
    init_schema(conn)                     # 幂等
    assert [r[1] for r in conn.execute("PRAGMA table_info(observations)")] == cols


def main():
    tests = [test_fragments_roundtrip, test_empty_is_null,
             test_bad_data_degrades, test_migration_adds_column]
    for t in tests:
        t()
        print("  ✓", t.__name__)
    print("OK · %d 条 fragments 规则通过" % len(tests))


if __name__ == "__main__":
    main()
