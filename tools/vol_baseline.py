# -*- coding: utf-8 -*-
"""全库卷次回放：用当前引擎把每张图重跑一遍，统计卷次补读到底帮了多少、错了几条。

背景（2026-11-08）：`(31)` 和 `(33)/(37)` 两个现场案例带出了「卷次补读」
（宽裁 + 2600 + 位置筛选 + 序列校验）。只验两张图不算数，这张表才算。

用法（项目根，**最好先停服务**，否则抢 CPU 会把耗时测歪）：

    python tools/vol_baseline.py              # 全部扫描
    python tools/vol_baseline.py --limit 10   # 只跑前 10 张

产出：`data/runtime/vol_baseline.json` + 终端汇总。**只读库**，不写任何业务数据。

三个数要盯：

- `saved`：库里旧值是空、重跑读出了卷次 —— 补读的功劳；
- `changed`：库里有值、重跑不一样 —— 可能是识别波动，**必须逐条看**；
- `dup`：同种次号出现重复卷次 —— 复本会天然重复，但非复本的重复就是读错了。
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.spine import SpineRecognizer  # noqa: E402

DB = ROOT / "data" / "runtime" / "booksync.db"
OUT = ROOT / "data" / "runtime" / "vol_baseline.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--main-class", default="I")
    args = ap.parse_args()

    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger("booksync").setLevel(logging.WARNING)

    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    scans = con.execute(
        "select scan_id, image_path from scans where image_path is not null "
        "order by scan_id").fetchall()
    if args.limit:
        scans = scans[:args.limit]

    rec = SpineRecognizer(ROOT / "data" / "runtime", ROOT / "weights" / "spine_seg.onnx")
    rows, t0 = [], time.time()
    total_saved = total_changed = 0
    for k, sc in enumerate(scans, 1):
        sid = sc["scan_id"]
        path = ROOT / "data" / "runtime" / "scans" / sc["image_path"]
        if not path.exists():
            continue
        old = {round(r["x"]): (r["volume_raw"] or "") for r in con.execute(
            "select x, volume_raw from observations where scan_id=?", (sid,))}
        try:
            res = rec.recognize(path.read_bytes(), main_class=args.main_class)
        except Exception as e:                      # noqa: BLE001
            print("scan %-3s 失败：%s" % (sid, e))
            continue
        saved, changed = [], []
        for b in res.books:
            ox = min(old, key=lambda x: abs(x - b.x)) if old else None
            ov = old.get(ox, "") if ox is not None and abs(ox - b.x) <= 30 else ""
            if b.volume and not ov:
                saved.append((round(b.x), b.cutter, b.volume))
            elif b.volume and ov and b.volume != ov:
                changed.append((round(b.x), ov, b.volume))
        dup = {f"{c}/{v}": n for (c, v), n in Counter(
            (b.cutter, b.volume) for b in res.books if b.volume).items() if n > 1}
        rows.append({"scan_id": sid, "books": len(res.books),
                     "with_vol": sum(1 for b in res.books if b.volume),
                     "saved": saved, "changed": changed, "dup": dup})
        total_saved += len(saved)
        total_changed += len(changed)
        print("scan %-3s 本 %2d 有卷次 %2d 救回 %d 变动 %d"
              % (sid, len(res.books), sum(1 for b in res.books if b.volume),
                 len(saved), len(changed)))

    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    print("跑了 %d 张，耗时 %.1fs" % (len(rows), time.time() - t0))
    print("救回 %d 条；变动 %d 条；结果存 %s" % (total_saved, total_changed, OUT))
    if total_changed:
        print("⚠ 变动要逐条看：可能只是识别波动，也可能是补读把号改错了。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
