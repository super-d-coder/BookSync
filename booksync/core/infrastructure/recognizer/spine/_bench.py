# -*- coding: utf-8 -*-
"""新引擎（spine）自测台 —— 只跑识别，不碰业务层/数据库。

用法（必须用装了 paddle 的环境，比如 paddle-gpu）：
    python -m booksync.core.infrastructure.recognizer.spine._bench
    python -m booksync.core.infrastructure.recognizer.spine._bench --images data/book/25A3-2.jpg --class I

口径与现役基线完全一致：`score.py` 的多重集交集（**不看位置**），
所以和「1处理.jpg → 31 条 / 28 正确」可以直接比。
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.spine import SpineRecognizer  # noqa: E402


def rd(p: Path) -> bytes:
    return p.read_bytes()


def norm_callno(s: str) -> str:
    """与基线 `score.py` 完全一致的比对口径：去册次 (1)、去空白、大写。"""
    import re
    s = re.sub(r"[\s\u3000]", "", str(s or ""))
    s = re.sub(r"\(\d+\)", "", s)
    return s.upper()


def multiset_score(pred: list[str], truth: list[str]):
    cp = Counter(norm_callno(x) for x in pred)
    ct = Counter(norm_callno(x) for x in truth)
    inter = sum((cp & ct).values())
    missed = sorted((ct - cp).elements())
    extra = sorted((cp - ct).elements())
    return inter, missed, extra


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="*", default=None)
    ap.add_argument("--class", dest="main_class", default="J")
    ap.add_argument("--truth", default="data/truth/34B-5-2.json")
    ap.add_argument("--model", default="weights/spine_seg.onnx")
    args = ap.parse_args()

    images = args.images or ["data/book/1处理.jpg"]
    rec = SpineRecognizer(ROOT / "data" / "runtime", ROOT / args.model)

    for img in images:
        p = Path(img) if Path(img).is_absolute() else ROOT / img
        t0 = time.time()
        cell = rec.recognize(rd(p), main_class=args.main_class)
        dt = time.time() - t0
        print(f"\n{'='*78}\n# {p.name}  → {cell.n_books} 本 / 读全 {cell.n_complete} / "
              f"{dt:.1f}s / 码={cell.cell_code}")
        for i, b in enumerate(cell.books, 1):
            flag = "" if b.is_complete else "   <<< 缺"
            print(f"  {i:>2}. x={b.x:>7.1f}  {(b.call_no or '-'):<22} {b.title or ''}{flag}")

        truth_file = ROOT / args.truth
        if truth_file.exists() and p.name in ("1处理.jpg", "1.jpg"):
            import json
            t = json.loads(truth_file.read_text(encoding="utf-8"))
            truth = [x["call_no"] for x in t["books"]]
            pred = [b.call_no for b in cell.books if b.call_no]
            inter, missed, extra = multiset_score(pred, truth)
            print(f"\n  真值 {len(truth)} 本 / 本引擎读到号 {len(pred)} 条 / "
                  f"**一字不差 {inter} 本（{inter/len(truth):.1%}）**")
            print(f"  漏（真值有、没读到）：{missed}")
            print(f"  多（读到、真值没有）：{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
