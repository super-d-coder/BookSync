# -*- coding: utf-8 -*-
"""批量体检：一堆图里，哪些不是"一格"，哪些会被引擎拒。

只跑分割（不跑 OCR），所以一张图 2~3 秒。

用法：
    python tools/check_images.py                # 默认扫 data/book/*.jpg
    python tools/check_images.py D:\照片\I类    # 扫别的目录
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np

from booksync.core.infrastructure.recognizer.spine import _shelf_levels
from booksync.core.infrastructure.recognizer.spine.seg import SpineSegmenter


def main() -> int:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "book"
    files = sorted(p for p in folder.glob("*.jpg"))
    if not files:
        print(f"{folder} 里没有 jpg")
        return 1

    seg = SpineSegmenter(ROOT / "weights" / "spine_seg.onnx", imgsz=1024, conf=0.25)
    print("%-22s %6s %6s %6s  %s" % ("图", "宽x高", "本数", "层数", "结论"))
    print("-" * 70)
    bad = 0
    for p in files:
        img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            print("%-22s 读不开" % p.name)
            continue
        h, w = img.shape[:2]
        spines = seg(img)
        lv = _shelf_levels(spines, h)
        ok = lv == 1 and len(spines) >= 5
        if not ok:
            bad += 1
        note = "OK" if ok else ("两层/多格 → 会被拒" if lv >= 2 else "切得太少，可能糊了")
        print("%-22s %6s %6d %6d  %s" % (p.name, f"{w}x{h}", len(spines), lv, note))
    print("-" * 70)
    print("共 %d 张，%d 张不能直接用" % (len(files), bad))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
