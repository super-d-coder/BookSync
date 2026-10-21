# -*- coding: utf-8 -*-
"""三种"让字变大"的方案：时间与效果对比。

关键背景（今天查实的）：PaddleOCR 有两道长度墙
  ① text_det_limit_side_len   ← config.DET_LIMIT 控制它
  ② text_det_max_side_limit   ← 默认 4000，**config 管不到**，只能 predict 时传
只改 ① 不改 ②，放大仍然会被压回 4000。

用法：<paddle-gpu>/python.exe tools/probe_seg_cost.py
"""
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from reader2 import config as C  # noqa: E402
from reader2 import scan  # noqa: E402

IMG = ROOT / "data" / "book" / "1.jpg"
Y0, Y1 = 1980, 2425
img = scan.load_image(IMG)
W = img.shape[1]
ocr = scan.get_ocr()


def run(nseg, zoom, limit_side, max_side):
    segs = scan.segment_bounds(W, nseg, C.OVERLAP)
    t0 = time.time()
    n = 0
    for x0, x1 in segs:
        band = img[Y0:Y1, x0:x1]
        rot = cv2.rotate(band, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if zoom != 1.0:
            rot = cv2.resize(rot, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        for v in ("orig", "clahe"):
            im = scan.enhance_clahe(rot) if v == "clahe" else rot
            # PaddleOCR 的包装层不透传 max_side_limit，只能走底层 pipeline
            page = list(ocr.paddlex_pipeline.predict(
                im, text_det_limit_side_len=limit_side,
                text_det_max_side_limit=max_side))[0]
            n += len(scan._unpack(page)[0])
    return time.time() - t0, n, max(int((x1 - x0) * zoom) for x0, x1 in segs)


CASES = [
    ("A 现状             ", 2, 2.0, 4000, 4000),
    ("B 只提 config 上限  ", 2, 2.0, 6000, 4000),
    ("C 两道都提          ", 2, 2.0, 6000, 6000),
    ("D 多段 + 两道都提   ", 3, 2.2, 6000, 6000),
]

print("书标带 y=1980..2425，图宽 4624，两路变体 —— 每项跑两遍，取第二遍（第一遍含 GPU 预热）\n")
print(f"{'方案':<20}{'次数':>4}{'最长边':>7}{'耗时':>8}{'检出块':>7}  实际送去检测的边长")
print("-" * 76)
for tag, nseg, zoom, ls, ms in CASES:
    run(nseg, zoom, ls, ms)                       # 预热
    dt, n, long_side = run(nseg, zoom, ls, ms)
    real = min(long_side, ls, ms)
    note = "被压到 4000" if long_side > min(ls, ms) else "原尺寸"
    print(f"{tag:<20}{nseg*2:>4}{long_side:>7}{dt:>7.1f}s{n:>7}  {real} ({note})")
