# -*- coding: utf-8 -*-
"""实测 LABEL_ZOOM=2.0 的真实代价。

已从源码确认（paddlex 3.x）：
  · det：`text_det_limit_type="max"` + `limit_side_len=4000` → 长边超 4000 会被压回 4000
        （processors.py: resize_image_type0）
  · rec：`CropByPolys(doc_preprocessor_images[idx], dt_polys)` —— 从**原始输入图**裁
        （pipelines/ocr/pipeline.py:411），所以 rec 拿到的确实是放大后的裁图

于是问题变成定量：同一段，1x / 1.605x / 2x 三种送入方式，检出数与文本差多少。

用法：<paddle-gpu>/python.exe tools/probe_zoom.py
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from reader2 import config as C  # noqa: E402
from reader2 import scan  # noqa: E402

CASES = [
    ("1.jpg  label seg0", "1.jpg", (1980, 2425), 0),
    ("1.jpg  label seg1", "1.jpg", (1980, 2425), 1),
    ("1处理.jpg label seg0", "1处理.jpg", (1822, 2250), 0),
]

print(f"DET_LIMIT={C.DET_LIMIT}  MODEL={C.OCR_MODEL}")
ocr = scan.get_ocr()


def run(rot, zoom):
    im = rot if zoom == 1.0 else cv2.resize(
        rot, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    texts, scores, _ = scan._unpack(ocr.predict(im)[0])
    return [str(t).strip() for t in texts], im.shape[1], im.shape[0]


for label, fname, (y0, y1), seg_i in CASES:
    p = ROOT / "data" / "book" / fname
    img = scan.load_image(p)
    if img is None:
        print(f"{label}: 读不到"); continue
    W = img.shape[1]
    x0, x1 = scan.segment_bounds(W)[seg_i]
    band = img[y0:y1, x0:x1]
    rot = cv2.rotate(band, cv2.ROTATE_90_COUNTERCLOCKWISE)
    long_side = rot.shape[0]

    print("\n" + "=" * 78)
    print(f"{label}   段=[{x0},{x1})  旋转后长边={long_side}")

    out = {}
    for tag, z in (("1.0x", 1.0), ("1.605x", 4000 / long_side), ("2.0x", 2.0)):
        texts, w, h = run(rot, z)
        out[tag] = texts
        print(f"  {tag:>7}: 输入 {w}x{h}  检出 {len(texts):>3} 块")

    a, c = out["2.0x"], out["1.0x"]
    only_c = [t for t in c if t not in a]
    only_a = [t for t in a if t not in c]
    print(f"  2.0x 相对 1.0x：少 {len(only_c)} 块 / 多 {len(only_a)} 块")
    if only_c:
        print(f"    只有 1.0x 读到（放大后丢了）：{only_c[:8]}")
    if only_a:
        print(f"    只有 2.0x 读到（放大后才出现）：{only_a[:8]}")
