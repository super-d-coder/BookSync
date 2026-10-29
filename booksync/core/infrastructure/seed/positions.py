# -*- coding: utf-8 -*-
"""从馆方登记表导入位置结构：floors / stacks / sides / cells。

用法（在项目根目录）::

    <python> -m booksync.core.infrastructure.seed.positions
    <python> -m booksync.core.infrastructure.seed.positions --db D:/tmp/t.db

幂等：重复跑只会清空这四张表再重建，不碰其它表。

数据源：`data/reference/3.4阅览室图书每列索书号--条形号.xlsx`（只读，不许写）
- 11 个 sheet 按架号分段；每 3 列一组 = 格位编号 | 起始索书号 | 终止索书号
- **本次只取格位编号**。索书号区间属于「参考基线」，留给后面的 cell_ranges。

楼层归属（2026-10-25 负责人确认，两次核对后定稿）：
- **7 层书架在 3 楼，6 层书架在 4 楼。**
- 所以楼层不由架号区间决定，而由**该架的层数**决定 —— 层数是物理事实，架号区间只是恰好吻合。
- 数据核验：架 1~34 全部 6 层（→4 楼），架 35~65 全部 7 层（→3 楼）。
- 若将来出现 6/7 以外的层数，脚本会直接报错而不是猜一个楼层。
"""
import argparse
import re
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]   # 项目根（core/infrastructure/seed/positions.py）
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.db.connection import connect, init_schema  # noqa: E402

XLSX = ROOT / "data/reference/3.4阅览室图书每列索书号--条形号.xlsx"
CELL_RE = re.compile(r"^(\d{1,3})([AB])-(\d{1,2})-(\d{1,2})$")

# 层数 -> 楼层。这是现场事实，不是推导。
FLOOR_BY_LEVELS = {7: 3, 6: 4}
FLOOR_NOTE = {3: "7 层书架", 4: "6 层书架"}


def read_cell_codes(xlsx=XLSX):
    """读取全部格位编号 -> OrderedDict{code: (stack_no, side, col_no, row_no)}。

    同时返回无法解析的编号清单：**宁可报出来，也不猜**。
    """
    from python_calamine import CalamineWorkbook

    wb = CalamineWorkbook.from_path(str(xlsx))
    out, bad = OrderedDict(), []
    for sheet in wb.sheet_names:
        for row in wb.get_sheet_by_name(sheet).to_python():
            for g in range(0, len(row) - 2, 3):
                code = str(row[g]).strip()
                if "-" not in code:
                    continue                      # 不是格位编号（表头/空行）
                m = CELL_RE.match(code)
                if m:
                    out[code] = (int(m.group(1)), m.group(2),
                                 int(m.group(3)), int(m.group(4)))
                elif code not in bad:
                    bad.append(code)              # 形如编号但解析不了，必须报出来
    return out, bad


def levels_of_stack(cells_map):
    """架 -> 层数（该架所有格的最大行号）。层数决定它属于哪一层楼。"""
    lv = {}
    for _sn, _sc, _col, row in cells_map.values():
        lv[_sn] = max(lv.get(_sn, 0), row)
    return lv


def seed(conn, cells_map):
    init_schema(conn)
    # 已有扫描数据时拒绝重导：cells 被 scans 外键引用，硬删会抛 IntegrityError。
    # 与其让用户看到一句英文报错，不如在这里说清楚该怎么办。
    # 只数"真的挂在某个格上的"扫描 —— 全是被拒的（cell_id 为空）时删 cells 不会破坏外键，
    # 那种情况下库是"表建好了但格位没导"，正好该让这里把格位补上。
    n_scan = conn.execute(
        "SELECT COUNT(*) FROM scans WHERE cell_id IS NOT NULL").fetchone()[0]
    if n_scan:
        raise SystemExit(
            "库里已有 %d 条扫描记录，重导位置会破坏外键。\n"
            "确实要重导的话：先把 booksync/data/booksync.db 备份，"
            "再清空 scans / observations / actions 三张表。" % n_scan)
    for t in ("cells", "sides", "stacks", "floors"):   # 有外键，倒序删
        conn.execute("DELETE FROM %s" % t)

    lv = levels_of_stack(cells_map)
    unknown = {sn: n for sn, n in lv.items() if n not in FLOOR_BY_LEVELS}
    if unknown:
        raise SystemExit("出现未知层数，拒绝猜测楼层：%s" % unknown)

    conn.executemany(
        "INSERT INTO floors(floor, opened, note) VALUES(?,?,?)",
        [(f, 1, FLOOR_NOTE[f]) for f in sorted(FLOOR_NOTE)])

    stack_nos = sorted(lv)
    conn.executemany(
        "INSERT INTO stacks(stack_no, floor) VALUES(?,?)",
        [(n, FLOOR_BY_LEVELS[lv[n]]) for n in stack_nos])

    stack_id_of = {r["stack_no"]: r["stack_id"]
                   for r in conn.execute("SELECT stack_no, stack_id FROM stacks")}
    side_keys = sorted({(v[0], v[1]) for v in cells_map.values()})
    conn.executemany(
        "INSERT INTO sides(stack_id, code) VALUES(?,?)",
        [(stack_id_of[n], sc) for n, sc in side_keys])

    side_id_of = {(r["stack_no"], r["code"]): r["side_id"] for r in conn.execute(
        "SELECT k.stack_no, s.code, s.side_id FROM sides s"
        " JOIN stacks k ON k.stack_id = s.stack_id")}
    conn.executemany(
        "INSERT INTO cells(side_id, col_no, row_no, code) VALUES(?,?,?,?)",
        [(side_id_of[(sn, sc)], col, row, code)
         for code, (sn, sc, col, row) in cells_map.items()])

    # 阅读链不落字段：它 100% 等于 ORDER BY stack_no, code（见 §5 决策）。
    conn.commit()
    return stack_nos, side_keys, lv


def verify(conn):
    """把关键不变量打出来 —— 出问题时能一眼看到是哪一层断了。"""
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    print()
    print("=== 校验 ===")
    print("sqlite :", __import__("sqlite3").sqlite_version)
    print("floors :", q("SELECT COUNT(*) FROM floors"),
          "->", [r["floor"] for r in conn.execute("SELECT floor FROM floors ORDER BY floor")])
    print("stacks :", q("SELECT COUNT(*) FROM stacks"),
          "范围", q("SELECT MIN(stack_no) FROM stacks"), "~", q("SELECT MAX(stack_no) FROM stacks"))
    print("sides  :", q("SELECT COUNT(*) FROM sides"))
    print("cells  :", q("SELECT COUNT(*) FROM cells"))

    print()
    print("楼层归属（按层数，不按架号区间）：")
    for r in conn.execute(
            "SELECT f.floor, f.note, MIN(k.stack_no) lo, MAX(k.stack_no) hi,"
            " COUNT(DISTINCT k.stack_id) n"
            " FROM floors f LEFT JOIN stacks k ON k.floor = f.floor"
            " GROUP BY f.floor ORDER BY f.floor"):
        print("   %d 层（%s）: 架 %d~%d，共 %d 架"
              % (r["floor"], r["note"], r["lo"], r["hi"], r["n"]))

    print()
    print("楼层 → 格数：")
    for r in conn.execute(
            "SELECT f.floor, COUNT(c.cell_id) n FROM floors f"
            " JOIN stacks k ON k.floor = f.floor"
            " JOIN sides s ON s.stack_id = k.stack_id"
            " JOIN cells c ON c.side_id = s.side_id"
            " GROUP BY f.floor ORDER BY f.floor"):
        print("   %d 层: %d 格" % (r["floor"], r["n"]))

    print()
    print("形态（每面的列数 × 行数）：")
    pat = {}
    for r in conn.execute(
            "SELECT s.side_id, COUNT(DISTINCT c.col_no) cs,"
            " COUNT(DISTINCT c.row_no) rs, COUNT(c.cell_id) n"
            " FROM sides s JOIN cells c ON c.side_id = s.side_id GROUP BY s.side_id"):
        key = (r["cs"], r["rs"], r["n"])
        pat[key] = pat.get(key, 0) + 1
    for k in sorted(pat):
        print("   %d 列 × %d 行 = %3d 格 : %3d 个面" % (k[0], k[1], k[2], pat[k]))

    print()
    print("抽查 34B（末格应为 34B-8-6）：")
    for r in conn.execute(
            "SELECT c.code, c.col_no, c.row_no FROM cells c"
            " JOIN sides s ON s.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = s.stack_id"
            " WHERE k.stack_no = 34 AND s.code = 'B'"
            " ORDER BY col_no, row_no LIMIT 2"):
        print("   ", r["code"], "列", r["col_no"], "行", r["row_no"])
    last = conn.execute(
        "SELECT c.code FROM cells c JOIN sides s ON s.side_id = c.side_id"
        " JOIN stacks k ON k.stack_id = s.stack_id"
        " WHERE k.stack_no = 34 AND s.code = 'B'"
        " ORDER BY c.col_no DESC, c.row_no DESC LIMIT 1").fetchone()
    print("    末格:", last["code"] if last else "-")


def ensure_seeded(conn, xlsx=XLSX) -> int:
    """库里一个格都没有时，从馆方登记表自动导入格位。返回导入条数（0 = 没做事）。

    为什么要有它：`python main.py` 在新机器上建出来的是**空表**，
    格位表不导的话，每一次上传都会被判 CELL_NOT_FOUND，界面上 130 个面全是 0 格 ——
    看起来像"系统坏了"，其实只是没人跑过导入脚本。
    有格位就什么都不做，所以重复启动是安全的。
    """
    if conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]:
        return 0
    if not Path(xlsx).exists():
        return 0
    cells_map, bad = read_cell_codes(xlsx)
    if bad:
        print("格位编号无法解析 %d 个（已跳过）：%s" % (len(bad), bad[:10]))
    if not cells_map:
        return 0
    seed(conn, cells_map)
    return len(cells_map)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="库文件路径（默认 booksync/data/booksync.db）")
    args = ap.parse_args()

    cells_map, bad = read_cell_codes()
    print("读到格位编号:", len(cells_map))
    if bad:
        print("无法解析的编号 %d 个：" % len(bad), bad[:10])

    conn = connect(args.db)
    stack_nos, side_keys, lv = seed(conn, cells_map)
    print("写入 stacks:", len(stack_nos), " sides:", len(side_keys))
    verify(conn)
    print()
    print("库文件:", args.db or "booksync/data/booksync.db")


if __name__ == "__main__":
    main()
