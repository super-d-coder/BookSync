# -*- coding: utf-8 -*-
"""量一件事：条码宽度能不能当"通用尺子"？

你们的方案是"按码宽把图缩放到统一大小"。这要求：
  同一套比例（书标带高、码到书底的距离）在**每一格**上都一样。

如果比值随格波动很小 → 码宽可以当尺子，切带不需要 YOLO。
如果波动很大 → 光靠码宽不够，归一化之后还得再找一次边界。

用法：<paddle-gpu>/python.exe tools/probe_scale.py
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import zxingcpp  # noqa: E402

from reader2 import locate, scan  # noqa: E402

FILES = ["1.jpg", "1处理.jpg", "2.jpg", "2处理.jpg", "3.jpg", "3处理.jpg",
         "4.jpg", "4处理.jpg", "5.jpg", "5处理.jpg"]

print(f"{'图':<12}{'码数':>4}{'码宽':>7}{'码宽/图宽':>10}"
      f"{'格高':>7}{'格高/码宽':>10}{'码距下板':>10}{'该值/码宽':>10}")
print("-" * 78)

rows = []
for f in FILES:
    p = ROOT / "data/book" / f
    img = scan.load_image(p)                     # 会转正
    if img is None:
        print(f"{f:<12} 读不到"); continue

    # 条码：位置 + 宽高
    bars = []
    for r in zxingcpp.read_barcodes(img):
        po = r.position
        xs = [po.top_left.x, po.top_right.x, po.bottom_left.x, po.bottom_right.x]
        ys = [po.top_left.y, po.top_right.y, po.bottom_left.y, po.bottom_right.y]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        bars.append((sum(ys) / 4.0, max(w, h)))   # 码宽 = 长边（条码的延展方向）
    if not bars:
        print(f"{f:<12} 0 码（整图解码失败）"); continue

    # 取最靠下的那个码（本格的码）
    cy, cw = max(bars, key=lambda b: b[0])
    b = locate.locate_bands(img)
    if b is None:
        print(f"{f:<12} 定位失败"); continue

    ratio_cell = b.height / cw
    ratio_pos = (cy - b.bottom) / cw
    print(f"{f:<12}{len(bars):>4}{cw:>7.0f}{cw / img.shape[1]:>10.3f}"
          f"{b.height:>7}{ratio_cell:>10.2f}{cy - b.bottom:>10.0f}{ratio_pos:>10.2f}")
    rows.append((f, cw, ratio_cell, ratio_pos))

if len(rows) >= 2:
    import statistics as st
    cells = [r[2] for r in rows]
    poss = [r[3] for r in rows]
    print("-" * 78)
    print(f"格高/码宽   ：min {min(cells):.2f}  max {max(cells):.2f}  "
          f"中位 {st.median(cells):.2f}  相对波动 {(max(cells)-min(cells))/st.median(cells):.1%}")
    print(f"码距下板/码宽：min {min(poss):.2f}  max {max(poss):.2f}  "
          f"中位 {st.median(poss):.2f}  相对波动 {(max(poss)-min(poss))/st.median(poss):.1%}")
