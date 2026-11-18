# -*- coding: utf-8 -*-
"""用**当前引擎**重跑某一次拍摄的识别，把新读数写回库（默认只看不改）。

为什么需要它：识别结果一旦落库就不会自己更新。引擎改了（比如 2026-11-16
种次号允许两个尾字母、首位按同格投票校正），**历史拍摄不会跟着变** ——
复核页看到的还是当时的读数。这个脚本让指定的拍摄重新算一次。

三条安全规则：
1. **默认 dry-run**，只打差异；写库必须显式 `--apply`。
2. **有人工处置的读数一律不动**（改号 / 待核查 / 已删除…）：人的结论优先。
   否则重跑一次会把馆员改过的号悄悄冲掉。
3. **本数不一致就拒绝写**（新旧分割出来的书数不同 = 对不齐位置，硬写会错位）。
   这种只出报告，让人重拍。

用法：
    python tools/recheck_scan.py --scan 106              # 看差异（不动库）
    python tools/recheck_scan.py --scan 106 --apply      # 真写（先自动备份库）
"""
import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.app.container import build            # noqa: E402
from booksync.core.app.settings import DB_PATH           # noqa: E402

COLS = ("cls_raw", "cls_conf", "cutter_raw", "cutter_conf",
        "title_raw", "volume_raw", "alternatives", "fragments")


def _frags_json(book) -> str | None:
    frags = getattr(book, "fragments", None) or ()
    if not frags:
        return None
    out = []
    for f in frags:
        # 引擎给的是 (x, text, score) 三元组或对象，两种都兜住
        out.append([round(getattr(f, "x", f[0]), 1),
                    getattr(f, "text", f[1]),
                    round(getattr(f, "score", f[2]), 3)])
    return json.dumps(out, ensure_ascii=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="用当前引擎重跑一次拍摄的识别")
    ap.add_argument("--scan", type=int, required=True, help="scan_id")
    ap.add_argument("--apply", action="store_true", help="真的写回库（默认只看）")
    ap.add_argument("--no-backup", action="store_true", help="--apply 时跳过备份")
    args = ap.parse_args()

    c = build()
    scan = c.scans.get(args.scan)
    if scan is None:
        print(f"scan_id={args.scan} 不存在")
        return 2
    if scan.status.value != "done":
        print(f"这条拍摄状态是 {scan.status.value}，只有 done 的才值得重算")
        return 2

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    old = conn.execute(
        "SELECT * FROM observations WHERE scan_id=? ORDER BY x", (args.scan,)).fetchall()
    busy = {r["obs_id"] for r in conn.execute(
        "SELECT DISTINCT obs_id FROM actions WHERE scan_id=? AND obs_id IS NOT NULL",
        (args.scan,))}

    img = c.files.read(scan.image_path)
    cell = c.recognizer.recognize(img, main_class="I")
    new = sorted(cell.books, key=lambda b: b.x)

    print(f"scan {args.scan}（{scan.cell_code or '无格'}）：库里 {len(old)} 条，"
          f"新引擎 {len(new)} 本，其中 {len(busy)} 条有人工处置（不动）")
    if len(new) != len(old):
        print("本数不一致 → 位置对不齐，**拒绝写**。这种请重拍，别硬改。")
        return 3

    # 按 x 最近配对（新旧都是从左到右，一一对应）
    used, pairs = set(), []
    for b in new:
        cand = min((r for r in old if r["obs_id"] not in used),
                   key=lambda r: abs(float(r["x"]) - b.x), default=None)
        if cand is None:
            break
        used.add(cand["obs_id"])
        pairs.append((cand, b))

    changed = skipped = 0
    for o, b in pairs:
        if o["obs_id"] in busy:
            skipped += 1
            continue
        diff = {k: (o[k], v) for k, v in (
            ("cls_raw", b.cls), ("cutter_raw", b.cutter),
            ("volume_raw", b.volume), ("title_raw", b.title)) if (o[k] or "") != (v or "")}
        if not diff:
            continue
        changed += 1
        print(f"  x={b.x:7.0f}  " + "  ".join(
            f"{k.split('_')[0]}: {a or '（空）'} → {v or '（空）'}" for k, (a, v) in diff.items()))

    print(f"\n要改 {changed} 本，跳过（有人工处置）{skipped} 条")
    if not args.apply:
        print("这是 dry-run。确认无误再加 --apply。")
        return 0
    if not changed:
        print("没有需要改的。")
        return 0

    if not args.no_backup:
        bak = Path(str(DB_PATH) + f".bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copyfile(DB_PATH, bak)
        print(f"已备份 → {bak.name}")

    with conn:
        for o, b in pairs:
            if o["obs_id"] in busy:
                continue
            conn.execute(
                "UPDATE observations SET cls_raw=?, cls_conf=?, cutter_raw=?, cutter_conf=?,"
                " title_raw=?, volume_raw=?, alternatives=?, fragments=? WHERE obs_id=?",
                (b.cls, b.cls_conf, b.cutter, b.cutter_conf, b.title, b.volume,
                 json.dumps(list(b.alternatives or []), ensure_ascii=False) or None,
                 _frags_json(b), o["obs_id"]))
    print(f"已写回 {changed} 条读数（人工处置的 {skipped} 条没动）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
