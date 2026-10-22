# -*- coding: utf-8 -*-
"""初始化（幂等，可重复跑）：

    .venv/bin/python server/seed.py            # 建表 + 34B 48 格 + 首轮巡查
    .venv/bin/python server/seed.py --catalog  # 另导入馆方 I 类在馆清单到 catalog（33547 行，较慢）

数据源唯一：`data/reference/3.4阅览室图书每列索书号--条形号.xlsx`（只读）。
- 该表是**无表头架位网格**：每 3 列一组 = 格位编号|起始索书号|终止索书号，`------`=空位；
- 34 列在 sheet `33-38`；34B = 8 排 × 6 层 = 48 格；
- 表是**实际摆放值**（已含错架）→ `cell_ranges.source='observed'`，只作参考基线不作判定依据；
- 已知有「起点>终点 / 相邻格不衔接」的格：**原样导入**，另记 `cell_ranges_anomaly` 台账。
"""
import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reader2.rules import sort_key  # noqa: E402
from server.db import connect, init_db  # noqa: E402

XLSX = ROOT / "data/reference/3.4阅览室图书每列索书号--条形号.xlsx"
SIDE = "34B"
SHEET = "33-38"


def norm_range_no(s: str):
    """馆方表里是 `I712.45 Y051B` 的「空格分隔」写法 → 统一成 `cls/cutter`。"""
    s = re.sub(r"\s+", " ", str(s or "").strip())
    if not s or set(s) <= {"-"}:
        return None                     # `------` / `----` = 空位
    parts = s.split(" ", 1)
    if len(parts) == 2:
        return f"{parts[0]}/{parts[1].replace(' ', '')}"
    return parts[0]


def load_side_cells(side=SIDE, sheet=SHEET):
    """-> {cell_id: (from_no|None, to_no|None)}，索书号已规范成 cls/cutter。"""
    from python_calamine import CalamineWorkbook
    wb = CalamineWorkbook.from_path(str(XLSX))
    rows = wb.get_sheet_by_name(sheet).to_python()
    cells = {}
    for r in rows:
        for g in range(0, len(r) - 2, 3):
            cid = str(r[g]).strip()
            if cid.startswith(side + "-"):
                cells[cid] = (norm_range_no(r[g + 1]), norm_range_no(r[g + 2]))
    return cells


def chain_order(cell_id: str):
    """蛇形阅读链的序：排内层递增（上→下）→ 换排 → 换列（示意图确认的方向）。"""
    _side, row, layer = cell_id.split("-")
    return (int(row), int(layer))


def find_anomalies(cells):
    """台账：空位 / 起点>终点 / 与链上前一格不衔接。只标记，不改数据。"""
    out = {}
    ordered = sorted(cells, key=chain_order)
    prev_cid, prev_to = None, None
    for cid in ordered:
        frm, to = cells[cid]
        if frm is None and to is None:
            out[cid] = ("empty", "馆方表记为空位（------）")
            continue
        if frm and to and sort_key(frm) > sort_key(to):
            out[cid] = ("inverted", f"起点 {frm} > 终点 {to}")
        elif prev_to and frm and sort_key(frm) < sort_key(prev_to):
            out[cid] = ("gap", f"起点 {frm} < 前一格({prev_cid})终点 {prev_to}")
        prev_cid = cid
        if to:
            prev_to = to
    return out


def seed(conn, with_catalog=False):
    init_db(conn)
    now = datetime.now().isoformat(timespec="seconds")

    cells = load_side_cells()
    assert len(cells) == 48, f"34B 应为 48 格，解析出 {len(cells)}（表结构变了？）"

    for cid in sorted(cells, key=chain_order):
        conn.execute("INSERT OR REPLACE INTO cells(cell_id, side, active) VALUES(?,?,1)",
                     (cid, SIDE))
    # cell_ranges：先清掉本面的 observed 旧行再插（幂等）
    conn.execute("DELETE FROM cell_ranges WHERE side=? AND source='observed'", (SIDE,))
    for cid in sorted(cells, key=chain_order):
        frm, to = cells[cid]
        if frm is None and to is None:
            continue
        conn.execute(
            "INSERT INTO cell_ranges(scope, side, cell_id, seg, from_no, to_no, dir, source, updated_at)"
            " VALUES('cell', ?, ?, 1, ?, ?, 'lr', 'observed', ?)",
            (SIDE, cid, frm, to, now))

    conn.execute("DELETE FROM cell_ranges_anomaly WHERE cell_id LIKE ?", (SIDE + "-%",))
    anomalies = find_anomalies(cells)
    for cid, (kind, detail) in anomalies.items():
        conn.execute("INSERT INTO cell_ranges_anomaly(cell_id, kind, detail, noted_at)"
                     " VALUES(?,?,?,?)", (cid, kind, detail, now))

    if not conn.execute("SELECT 1 FROM rounds WHERE status='open' LIMIT 1").fetchone():
        conn.execute("INSERT INTO rounds(round_id, name, status, started_at)"
                     " VALUES('r_001','首轮巡查','open',?)", (now,))

    n_cat = 0
    if with_catalog:
        n_cat = import_catalog(conn)

    conn.commit()
    return len(cells), anomalies, n_cat


def import_catalog(conn):
    """I 类在馆清单 → catalog（背景参考；注意不含 34 架，34B 的书查不到是正常的）。"""
    from python_calamine import CalamineWorkbook
    src = ROOT / "data/reference/4层I类在馆33547册.xlsx"
    wb = CalamineWorkbook.from_path(str(src))
    rows = wb.get_sheet_by_name(wb.sheet_names[0]).to_python()
    header = [str(h).strip() for h in rows[0]]

    def col(*names):
        for n in names:
            if n in header:
                return header.index(n)
        return None

    c_bar, c_title = col("条码号"), col("题名")
    c_author, c_call = col("著者", "作者"), col("索书号")
    c_shelf, c_loc, c_status = col("架位号"), col("馆藏地点", "馆藏地"), col("流通状态")
    if c_bar is None:
        return 0
    n = 0
    for r in rows[1:]:
        bar = str(r[c_bar]).strip() if c_bar < len(r) else ""
        if not bar:
            continue

        def v(i):
            return str(r[i]).strip() if i is not None and i < len(r) else None

        shelf = v(c_shelf) or ""
        conn.execute(
            "INSERT OR REPLACE INTO catalog(barcode,title,author,call_no,shelf_side,shelf_cell,location,status)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (bar, v(c_title), v(c_author), v(c_call), shelf, None, v(c_loc), v(c_status)))
        n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", action="store_true", help="同时导入 I 类在馆清单（慢）")
    args = ap.parse_args()
    conn = connect()
    n_cells, anomalies, n_cat = seed(conn, with_catalog=args.catalog)
    print(f"cells: {n_cells} 格（{SIDE}）")
    print(f"cell_ranges: {conn.execute('SELECT COUNT(*) FROM cell_ranges').fetchone()[0]} 行")
    print(f"anomaly 台账: {len(anomalies)} 格")
    for cid, (kind, detail) in sorted(anomalies.items()):
        print(f"  {cid:10s} {kind:9s} {detail}")
    if n_cat:
        print(f"catalog: {n_cat} 行")
    print(f"rounds: {[dict(r) for r in conn.execute('SELECT round_id,name,status FROM rounds')]}")


if __name__ == "__main__":
    main()
