# -*- coding: utf-8 -*-
"""识别后端对照：同一张真值图，跑一遍，报 耗时 / 有号 / 正确率。

用法（在项目根跑）：

    python tools/ocr_bench.py                 # 用当前配置
    python tools/ocr_bench.py --image 1处理    # 换图（data/book/<名字>.jpg）
    BOOKSYNC_OCR_BACKEND=onnx python tools/ocr_bench.py
    BOOKSYNC_OCR_BACKEND=paddle python tools/ocr_bench.py

能改的开关（都是环境变量）：
    BOOKSYNC_OCR_BACKEND   onnx | paddle         默认 onnx（纯 CPU）；paddle 要人工指定
    BOOKSYNC_OCR_PROFILE   medium | mobile       默认按设备（GPU=medium / CPU=mobile）
    BOOKSYNC_DET_LIMIT     检测长边上限           默认 CPU 1280 / GPU 4000
    BOOKSYNC_SKIP_TITLE    1 | 0 | auto           默认 auto（降档时跳过书名趟）

真值文件：data/truth/<格号>.export.json（现在只有 34B-5-2 → 用 1处理.jpg）
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="1处理", help="data/book/ 下的图名（不带后缀）")
    ap.add_argument("--truth", default="34B-5-2", help="data/truth/ 下的真值名")
    ap.add_argument("--main-class", default="J",
                    help="这一面的主类字母（决定分类号形状，传错整面读不出来）")
    args = ap.parse_args()

    img_path = ROOT / "data" / "book" / f"{args.image}.jpg"
    truth_path = ROOT / "data" / "truth" / f"{args.truth}.export.json"
    if not img_path.exists():
        print(f"找不到图：{img_path}")
        return 1
    if not truth_path.exists():
        print(f"找不到真值：{truth_path}")
        return 1

    import booksync.core.infrastructure.recognizer.spine as S
    from booksync.core.infrastructure.recognizer.spine import read as R

    truth = json.load(open(truth_path, encoding="utf-8"))
    want = Counter(b["call_no"] for b in truth["books"] if b.get("call_no"))

    prof = S.OCR_PROFILE or R.default_profile()
    det = os.environ.get("BOOKSYNC_DET_LIMIT") or (
        R.DET_LIMIT_CPU if prof == "mobile" else R.DET_LIMIT)
    print("后端=%s 档位=%s 检测上限=%s 书名趟=%s 图=%s 真值=%s(%d本)"
          % (R.BACKEND, prof, det,
             "关" if S._skip_title(prof) else "开", img_path.name,
             truth.get("cell_id", args.truth), sum(want.values())))

    # 把"到底用什么在跑"打出来 —— 免得看数字时还要猜是不是悄悄用了 GPU
    try:
        import onnxruntime as ort
        provs = ort.get_available_providers()
        if "CUDAExecutionProvider" in provs:
            device = "GPU（CUDAExecutionProvider 可用）"
        else:
            device = "CPU（onnxruntime 无 CUDA provider）"
        print("推理设备=%s" % device)
    except Exception:                            # noqa: BLE001
        pass

    rec = S.SpineRecognizer(Path(os.environ.get("TEMP", ".")) / "bs_bench",
                            ROOT / "weights" / "spine_seg.onnx")
    t = time.time()
    cell = rec.recognize(img_path.read_bytes(), main_class=args.main_class)
    dt = time.time() - t

    def key(b):
        k = b.call_no or ""
        vol = getattr(b, "volume", None)
        return (k + (" " + vol if (k and vol) else "")).strip()

    got = Counter(key(b) for b in cell.books if b.call_no)
    hit = sum((got & want).values())
    print("耗时 %.1fs | 本数 %d | 有号 %d | 对 %d/%d (%.0f%%)"
          % (dt, len(cell.books), sum(got.values()), hit, sum(want.values()),
             100.0 * hit / max(1, sum(want.values()))))
    if hit < sum(want.values()):
        print("  缺: %s" % (list((want - got).elements())[:8],))
        print("  多: %s" % (list((got - want).elements())[:8],))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
