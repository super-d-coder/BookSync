# -*- coding: utf-8 -*-
"""离线验证：能不能用「格级首尾索书号」反推格号（2026-11-05）。

背景（负责人拍板的自动化方案）：I 类全没贴一维码，格号现在只能手输；
馆长要求自动化。`3.4阅览室图书每列索书号--条形号.xlsx` 给了 6417 格的
首尾索书号 —— 如果"识别出的一串号"能稳定反推出它属于哪个格，
拍摄页就可以自动填格号，手输降级成兜底。

这个脚本**只读**：拿库里已拍的格，模拟一遍反推，和真实格号对答案。
它不改任何数据，也不接拍摄页 —— 通不通过都先看数字。

用法（在项目根跑）：

    python tools/cell_infer_probe.py --side 25A           # 限定面内反推（推荐）
    python tools/cell_infer_probe.py --side 25A 25A-2-2   # 只看一格
    python tools/cell_infer_probe.py                      # 全馆反推（会看到命中十几个格）

口径：
    · 只用**引擎读到的号**（source='ocr'），补录的不算；
    · 每本书对 6417 格逐个查"首尾区间是否包含它"（闭区间，按 call_key 比）；
    · 按格投票，命中最多的格就是推断结果；和真实格号对答案。
"""
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from python_calamine import CalamineWorkbook

from booksync.core.domain.stocktake.model.callno import in_range
from booksync.core.infrastructure.db.connection import connect
from booksync.core.infrastructure.reference.cell_ranges import XlsxCellRanges

TABLE = ROOT / "data" / "reference" / "3.4阅览室图书每列索书号--条形号.xlsx"


def load_ranges():
    """{格号: (首号原文, 尾号原文)}，**已剔除区间不可信的格**。

    剔除规则不在这里 —— 住在 `infrastructure/reference/cell_ranges.py`，
    业务里认格用的也是那一份。这个脚本只做离线对照，不能自己再写一套
    （否则"探针说能认、真接口认不出"这种鬼故事迟早发生）。
    """
    r = XlsxCellRanges(TABLE)
    st = r.stats
    print(f"3.4 表：{st['cells'] + st['dropped']} 格，其中 {st['dropped']} 格区间不可信"
          f"被剔除，参与反推 {st['cells']} 格")
    out = {}
    for side in {c.split("-", 1)[0] for c in _all_codes(TABLE)}:
        out.update(r.ranges_of_side(side))
    return out


def _all_codes(table: Path):
    """表里出现的全部格号（用来枚举面）。XlsxCellRanges 按面取，得先知道有哪些面。"""
    wb = CalamineWorkbook.from_path(str(table))
    for sn in wb.sheet_names:
        for row in wb.get_sheet_by_name(sn).to_python():
            for i in range(0, len(row) - 2, 3):
                code = str(row[i] or "").strip().upper()
                if "-" in code:
                    yield code


def main() -> int:
    args = sys.argv[1:]
    only = args[0] if args and not args[0].startswith("--") else None
    side = None
    if "--side" in args:
        side = args[args.index("--side") + 1]
    cells = load_ranges()
    if side:
        cells = {g: v for g, v in cells.items() if g.startswith(side)}
        print(f"限定在 {side} 面内反推（馆员按面清点）：{len(cells)} 格")
    else:
        print("⚠ 全馆 6417 格反推 —— 不同面的号段相同，一个号会命中十几个格，看下面数字就明白")

    conn = connect()
    scans = conn.execute(
        "SELECT s.scan_id, s.cell_id, c.code FROM scans s JOIN cells c ON c.cell_id=s.cell_id "
        "WHERE s.status='done' ORDER BY c.code").fetchall()

    total_ok = total = 0
    for s in scans:
        code = s["code"]
        if only and code != only:
            continue
        if s["cell_id"] is None:
            continue
        books = conn.execute(
            "SELECT cls_raw, cutter_raw FROM observations "
            "WHERE scan_id=? AND source='ocr'", (s["scan_id"],)).fetchall()
        calls = [(f"{r['cls_raw']}/{r['cutter_raw']}" if r['cutter_raw'] else r['cls_raw'])
                 for r in books if r['cls_raw'] and r['cutter_raw']]
        if not calls:
            print(f"{code:10s} 本数 0 —— 跳过")
            continue

        votes = Counter()
        for c in calls:
            for g, (lo, hi) in cells.items():
                if in_range(c, lo, hi):
                    votes[g] += 1

        best, n = (votes.most_common(1)[0] if votes else (None, 0))
        top2 = votes.most_common(2)
        gap = (n - top2[1][1]) if len(top2) > 1 else n
        conf = n / len(calls)
        hit = best == code
        total += 1
        total_ok += hit
        flag = "✓" if hit else "✗"
        print(f"{code:10s} {len(calls):2d} 本有号 → 推回 {str(best):10s} "
              f"({n}/{len(calls)}={conf:.0%}, 次优差 {gap})  {flag}")

    conn.close()
    if total:
        print(f"\n{total} 个已拍格里推对了 {total_ok} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
