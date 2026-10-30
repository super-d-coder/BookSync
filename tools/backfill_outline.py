# -*- coding: utf-8 -*-
"""给**老数据**补 `observations.outline`（只补轮廓，不动读数）。

为什么需要：
    `outline` 是 `spine` 引擎（10-30 起默认）才会产出的字段。10-29 之前那些
    由旧引擎 `real` 读出来的 done 记录，`outline` 全是 NULL —— 复核页只能
    退回"竖线 + 经验黄框"，看起来跟没做一样。

它做什么：
    对每条 done 的拍摄，重新跑一遍**分割**（不跑 OCR，0.1 秒/张），
    把每本书的 mask 轮廓按 x 匹配到已有读数上，写回 `observations.outline`。

它不做什么：
    · **不改任何读数**（cls/cutter/title 一个字都不动）；
    · 不改 scan 状态、不产生新行；
    · 不跑识别模型（只加载分割 onnx）。

匹配规则（错了只会画错框，不会影响对账）：
    1. 只取画面**上半部分**的书（`bbox.top < 0.6H`）——照片下面通常露着
       下一格的书，它们不是这一格的；
    2. 丢掉窄条假框（宽度 < 中位数 40%）；
    3. 每本**有索书号**的读数，取 x 最近的轮廓；距离超过
       `max(40, 0.7 × 中位书宽)` 就不写（宁缺勿错）。

跑法（先 dry-run 看匹配率，再真写）：
    python tools/backfill_outline.py --dry-run
    python tools/backfill_outline.py
    python tools/backfill_outline.py --force     # 覆盖已有的 outline

可逆：想全部清掉就 `UPDATE observations SET outline=NULL;`。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from booksync.core.app import settings
from booksync.core.infrastructure.db.connection import connect, init_schema
from booksync.core.infrastructure.recognizer.spine.seg import SpineSegmenter
from booksync.core.infrastructure.storage.repo import LocalFileStorage


def imread(path: Path):
    """cv2.imread 在 Windows 上读不了中文路径，必须走 imdecode。"""
    buf = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if buf.size else None


def pick_top_row(spines, H: int):
    """只留这一格的书（画面下半部分通常是下一格）。"""
    return [s for s in spines if s.bbox[1] < 0.60 * H]


def main() -> int:
    ap = argparse.ArgumentParser(description="给老数据补 observations.outline")
    ap.add_argument("--db", default=str(settings.DB_PATH))
    ap.add_argument("--dry-run", action="store_true", help="只打印匹配率，不写库")
    ap.add_argument("--force", action="store_true", help="覆盖已有的 outline")
    args = ap.parse_args()

    conn = connect(Path(args.db))
    init_schema(conn)
    files = LocalFileStorage(settings.DATA_DIR / "scans")
    seg = SpineSegmenter(settings.SPINE_MODEL)

    where = "" if args.force else " AND (o.outline IS NULL OR o.outline = '')"
    scans = conn.execute(
        "SELECT s.scan_id, c.code AS cell_code, s.image_path"
        " FROM scans s LEFT JOIN cells c ON c.cell_id = s.cell_id"
        " WHERE s.status = 'done' ORDER BY s.scan_id").fetchall()

    total_obs = total_hit = 0
    for sc in scans:
        img = imread(files.root / sc["image_path"])
        if img is None:
            print(f'  ! scan {sc["scan_id"]} {sc["cell_code"] or "?"}：原图读不出来，跳过')
            continue
        H = img.shape[0]
        spines = pick_top_row(seg(img), H)
        if not spines:
            print(f'  - scan {sc["scan_id"]} {sc["cell_code"] or "?"}：没有可用的书轮廓')
            continue
        widths = [s.width_px for s in spines]
        med = median(widths)
        spines = [s for s in spines if s.width_px >= 0.40 * med]
        cap = max(40.0, 0.7 * med)

        rows = conn.execute(
            "SELECT o.obs_id, o.x FROM observations o"
            " WHERE o.scan_id = ? AND o.cls_raw IS NOT NULL" + where,
            (sc["scan_id"],)).fetchall()
        hit = miss = 0
        for r in rows:
            best, best_d = None, 1e18
            for s in spines:
                d = abs(float(r["x"]) - s.x)
                if d < best_d:
                    best, best_d = s, d
            if best is None or best_d > cap:
                miss += 1
                continue
            hit += 1
            if not args.dry_run:
                conn.execute(
                    "UPDATE observations SET outline = ? WHERE obs_id = ?",
                    (json.dumps([[round(float(x), 1), round(float(y), 1)]
                                 for x, y in best.outline], ensure_ascii=False),
                     int(r["obs_id"])))
        if not args.dry_run:
            conn.commit()
        total_obs += hit + miss
        total_hit += hit
        print(f'  {"[dry] " if args.dry_run else ""}scan {sc["scan_id"]:>3} '
              f'{sc["cell_code"] or "?":8s} 轮廓 {len(spines):2d} · '
              f'书 {hit + miss:2d} · 配上 {hit:2d} · 没配上 {miss}')

    rate = (100.0 * total_hit / total_obs) if total_obs else 0.0
    print(f'{"[dry-run] " if args.dry_run else ""}合计 {total_hit}/{total_obs} '
          f'（{rate:.1f}%）')
    if args.dry_run:
        print("这是 dry-run，没有写库。去掉 --dry-run 再跑一次才生效。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
