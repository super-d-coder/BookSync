# -*- coding: utf-8 -*-
"""引擎适配层。对外只有两个入口：

    run(image_path) -> dict        # 引擎黑盒输出（与 reader2 result.json 同构）
    inspect_barcodes(image_path)   # 条码检验用：codes + 像素宽（不依赖 OCR，永远真跑）

模式（环境变量 BOOKSYNC_ENGINE = auto|real|mock，默认 auto）：
- real：调 reader2.run_all.run()（需要 paddleocr；GPU/CPU 均可）
- mock：本机装不上 PaddleOCR 时的退路（任务书 §四 明确授权）。
  返回由 data/truth/34B-5-2.export.json 派生的固定结果，engine_ver 标明 mock，
  x 坐标按上传图宽度均匀合成 —— **识别内容是真值不是识别**，交付说明里已声明。

引擎输出是黑盒：不改 result.json 结构，字段映射在 main.py 的入库层做。
"""
import os
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CELL_CODE_RE = re.compile(r"^\d{1,3}[A-Z]-\d{1,2}-\d{1,2}$")

_MODE = None


def mode() -> str:
    global _MODE
    if _MODE is None:
        want = os.environ.get("BOOKSYNC_ENGINE", "auto")
        if want in ("real", "mock"):
            _MODE = want
        else:
            try:
                import paddleocr  # noqa: F401
                _MODE = "real"
            except Exception:
                _MODE = "mock"
    return _MODE


def prewarm():
    """服务启动时预热 OCR 单例（否则首个请求多 ~6s）。mock 模式无事可做。"""
    if mode() == "real":
        from reader2 import scan
        scan.prewarm()


def load_image(image_path):
    from reader2 import scan
    return scan.load_image(image_path)


def inspect_barcodes(img):
    """分带扫描解码（复用引擎的踩坑经验：整图读会漏），带位置与像素宽。

    返回 [{"text","x0","x1","y","width"}...]，按 y 从上到下；格位码在最下层板。
    """
    try:
        import zxingcpp
    except ImportError:
        return None          # None = 本机无解码能力（与「解出 0 个」区分开）
    import cv2
    seen, out = {}, []
    H = img.shape[0]
    nstrip = 7
    step = max(1, H // nstrip)
    for i in range(nstrip):
        y0 = max(0, i * step - step // 2)
        y1 = min(H, (i + 1) * step + step // 2)
        strip = img[y0:y1, :]
        variants = [strip]
        grey = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        _, bw = cv2.threshold(grey, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        variants.append(cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR))
        for im in variants:
            for r in zxingcpp.read_barcodes(im):
                t = (r.text or "").strip()
                if not t or t in seen:
                    continue
                po = r.position
                xs = [po.top_left.x, po.top_right.x, po.bottom_left.x, po.bottom_right.x]
                ys = [po.top_left.y, po.top_right.y, po.bottom_left.y, po.bottom_right.y]
                rec = {"text": t, "x0": min(xs), "x1": max(xs),
                       "y": y0 + sum(ys) / 4, "width": max(xs) - min(xs)}
                seen[t] = rec
                out.append(rec)
    out.sort(key=lambda r: r["y"])
    return out


def run(image_path, img=None) -> dict:
    """引擎黑盒。返回 reader2 result.json 同构 dict + engine_ver / elapsed_ms。"""
    t0 = time.time()
    if mode() == "real":
        from reader2.run_all import run as engine_run
        result = engine_run(image_path, use_truth=False)
        result["engine_ver"] = "reader2-real"
    else:
        result = _mock_result(image_path, img=img)
        result["engine_ver"] = "mock-truth-34B-5-2"
    result["elapsed_ms"] = int((time.time() - t0) * 1000)
    return result


def _mock_result(image_path, img=None) -> dict:
    """truth 派生的固定结果（字段与 build.py 的 records 对齐）。"""
    truth = json.loads(
        (ROOT / "data/truth/34B-5-2.export.json").read_text(encoding="utf-8"))
    if img is None:
        img = load_image(image_path)
    H, W = (img.shape[:2] if img is not None else (2430, 4470))
    books = truth["books"]
    n = len(books)
    records = []
    for i, b in enumerate(books):
        call_no = re.sub(r"\s+", "", b["call_no"])
        cls, _, cutter = call_no.partition("/")
        x = round(W * (i + 0.5) / n, 1)
        records.append({
            "index": i + 1,
            "kind": "pair" if cutter else "cls_only",
            "x": x,
            "call_no": call_no,
            "complete": bool(cutter),
            "flags": [] if cutter else ["CLS_ONLY"],
            "cls": cls, "cutter": cutter or None,
            "cls_alts": [], "cutter_alts": [],
            "cls_at": x - 8, "cutter_at": x + 8,
            "cls_score": 0.99, "cutter_score": 0.99 if cutter else None,
            "title_text": b.get("title", ""), "title_raw": [],
        })
    return {
        "image": str(image_path),
        "bands": {"label": (int(H * 0.78), int(H * 0.97)),
                  "spine": (int(H * 0.05), int(H * 0.78))},
        "cell_codes": ["34B-5-2"],
        "pairing": "mock",
        "records": records,
        "unmatched_cutter": [], "spine_only": [], "label_other": [],
        "eval": None,
    }
