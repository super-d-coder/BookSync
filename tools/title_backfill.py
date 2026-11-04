# -*- coding: utf-8 -*-
"""题名反查体检：按索书号去馆藏清单查书名，看覆盖率、改动了哪些、哪些只敢当提示。

**只读，不写库。** 用来回答三个问题：
  1. 这一格有多少本能查到书名？（清单只有「在馆」的 I 类，借出的查不到）
  2. 查到之后有多少和识别结果不一样？（那就是被纠正的错字/缺字）
  3. 有多少"查到了但不敢用"？（同一索书号下是整套书的不同卷，清单只登记了其中一卷）

用法：
    .venv\\Scripts\\python.exe tools\\title_backfill.py            # 全部有扫描记录的格
    .venv\\Scripts\\python.exe tools\\title_backfill.py 25A-2-2    # 只看一格
    .venv\\Scripts\\python.exe tools\\title_backfill.py --json out.json
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from booksync.core.app.container import build                              # noqa: E402
from booksync.core.domain.stocktake.model.title_text import (             # noqa: E402
    split_call, title_similar)


def scan_cell(conn, titles, cell_code):
    rows = list(conn.execute(
        """select o.obs_id, o.x, o.cls_raw, o.cutter_raw, o.volume_raw, o.title_raw
           from observations o
           join scans s on s.scan_id = o.scan_id
           join cells c on c.cell_id = s.cell_id
           where c.code = ? and s.status = 'done'
             and o.cls_raw is not null and o.cls_raw <> ''
             and o.cutter_raw is not null and o.cutter_raw <> ''
           order by o.x""", (cell_code,)))

    out = {"cell": cell_code, "total": len(rows), "found": 0, "used": 0,
           "changed": 0, "hint_only": 0, "none": 0, "items": []}
    for r in rows:
        obs_id, _x, cls, cutter, vol, ocr = r
        call = f"{cls}/{cutter}"
        cat = titles.title_of(call, vol)
        use = bool(cat) and (
            not (ocr or "").strip() or title_similar(ocr, cat))
        if cat:
            out["found"] += 1
        if use:
            out["used"] += 1
            if cat != (ocr or "").strip():
                out["changed"] += 1
        elif cat:
            out["hint_only"] += 1
            if cat == (ocr or "").strip():
                out["used"] += 1          # 本来就一样，显示上等于没变
                out["hint_only"] -= 1
        else:
            out["none"] += 1
        out["items"].append({
            "obs_id": obs_id, "call_no": call, "volume": vol,
            "ocr": ocr, "catalog": cat,
            "action": "used" if use else ("hint" if cat else "none"),
            "changed": bool(use and cat != (ocr or "").strip()),
        })
    return out


def main(argv):
    want_json = "--json" in argv
    args = [a for a in argv if not a.startswith("--")]
    only = args[0] if args else None

    c = build()
    conn, titles = c.conn, c.titles
    cells = [r[0] for r in conn.execute(
        """select distinct c.code from cells c
           join scans s on s.cell_id = c.cell_id
           where s.status = 'done' order by c.code""")]
    if only:
        cells = [x for x in cells if x == only]
        if not cells:
            print(f"没有找到有扫描记录的格：{only}")
            return 1

    print(f"对账清单：{c.catalog.source}")
    print(f"题名清单：{titles.stats()}")
    print(f"{'格':<10}{'条数':>6}{'查到':>6}{'采用':>6}{'改动':>6}{'仅提示':>7}{'查不到':>7}")
    total = {"total": 0, "found": 0, "used": 0, "changed": 0,
             "hint_only": 0, "none": 0}
    results = []
    for code in cells:
        r = scan_cell(conn, titles, code)
        results.append(r)
        for k in total:
            total[k] += r[k]
        print(f"{code:<10}{r['total']:>6}{r['found']:>6}{r['used']:>6}"
              f"{r['changed']:>6}{r['hint_only']:>7}{r['none']:>7}")

    print(f"{'合计':<10}{total['total']:>6}{total['found']:>6}{total['used']:>6}"
          f"{total['changed']:>6}{total['hint_only']:>7}{total['none']:>7}")

    print("\n被清单纠正的例子：")
    shown = 0
    for r in results:
        for it in r["items"]:
            if it["changed"] and shown < 12:
                print(f"  {r['cell']} 「{it['ocr']}」→「{it['catalog']}」")
                shown += 1
    if not shown:
        print("  （没有）")

    print("\n查到了但只当提示的：")
    shown = 0
    for r in results:
        for it in r["items"]:
            if it["action"] == "hint" and shown < 6:
                print(f"  {r['cell']} 「{it['ocr']}」 vs 清单「{it['catalog']}」")
                shown += 1
    if not shown:
        print("  （没有）")

    if want_json:
        out = Path(argv[argv.index("--json") + 1])
        out.write_text(json.dumps(
            {"summary": total, "cells": results}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"\n明细已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
