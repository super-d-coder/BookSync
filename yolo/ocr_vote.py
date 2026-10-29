# -*- coding: utf-8 -*-
"""读 yolo_pipeline.py --dump-dir 裁出来的单本图，用**三路投票**出索书号。

为什么要有这个文件（而不是在 yolo_pipeline 里直接读）：
  · YOLO 要 torch/ultralytics → 只装在 `default` venv
  · PaddleOCR 要 GPU → 只有 `paddle-gpu` venv（那边没有 torch）
  · `default` venv 的 paddleocr 是 CPU 版：32 本实测 **286 秒**，三路投票等于 15 分钟
  所以拆成两段进程，各自用自己的 venv。

三路投票照搬 reader2 的思路（它靠这个从 68.8% 干到 87.5%）：
  A 原样         —— 基准
  B CLAHE 增强   —— 压反光/阴影（书架最麻烦的干扰）
  C 放大到 1280  —— 书标字高翻倍，形近字（J/8、X/G、Z/T）靠这个分开
每路独立挑一次分类号/种次号，然后投票：3 路一致最可信，2 路次之，1 路标低置信。

用法：
  GPU="C:/Users/li119/.workbuddy/binaries/python/envs/paddle-gpu/Scripts/python.exe"
  "$GPU" _archive/yolo/ocr_vote.py --dir _archive/yolo/dump/1处理 --truth
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
PROJ = ROOT.parent.parent
RULES_PATH = PROJ / "_archive" / "snapshots" / "reader2_improved_20260927" / "rules.py"
TRUTH_PATH = PROJ / "data" / "truth" / "34B-5-2.export.json"


def load_rules():
    if not RULES_PATH.exists():
        raise SystemExit(f"找不到 rules.py：{RULES_PATH}")
    spec = importlib.util.spec_from_file_location("r2rules", RULES_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def imread_u(p):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def resize_to_width(img, width):
    if img.shape[1] == width:
        return img
    f = width / max(img.shape[1], 1)
    return cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)


def clahe_lab(img):
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    return cv2.cvtColor(cv2.merge((cv2.createCLAHE(2.5, (8, 8)).apply(l), a, b)),
                        cv2.COLOR_LAB2BGR)


def pad_white(img, px=12):
    return cv2.copyMakeBorder(img, px, px, px, px, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def make_variants(crop):
    """竖脊 → 横排，并给出三路变体。

    宽度目标按「字高」反推，不是拍脑袋：crop 宽 ≈ 一本书脊 ≈ 120~220px，
    书标竖排两列各占 ~15% 宽，所以转 90° 后字高 ≈ crop.shape[1] × 0.15。
    要字高到 reader2 那一档（44.5px），目标宽得 ≈ 1600。第一版用 640，
    字高只有 15px，OCR 全读不出 —— 这是逐本方案最初只有 62.5% 的头号原因。
    """
    base = crop
    if base.shape[0] > base.shape[1]:          # 竖脊：顺时针转 90° 让文字躺平
        base = cv2.rotate(base, cv2.ROTATE_90_CLOCKWISE)
    return [
        ("orig",  pad_white(resize_to_width(base, 1600))),
        ("clahe", pad_white(clahe_lab(resize_to_width(base, 1600)))),
        ("zoom",  pad_white(resize_to_width(base, 2600))),
    ]


def build_ocr(lang="ch"):
    from paddleocr import PaddleOCR
    for kw in ({"use_textline_orientation": True, "enable_mkldnn": False,
                "use_doc_orientation_classify": False, "use_doc_unwarping": False,
                "device": "gpu"},
               {"use_textline_orientation": True, "enable_mkldnn": False, "device": "gpu"},
               {"use_textline_orientation": True, "enable_mkldnn": False}):
        try:
            return PaddleOCR(lang=lang, **kw)
        except (TypeError, ValueError) as e:
            last = e
            continue
    print(f"[ocr] 退到默认参数（{last}）", file=sys.stderr)
    return PaddleOCR(lang=lang)


def ocr_tokens(ocr, img):
    page = ocr.predict(img)[0]
    d = page if isinstance(page, dict) else {}
    texts = [str(t) for t in (d.get("rec_texts") or [])]
    scores = [float(s) for s in (d.get("rec_scores") or [])]
    return texts, (float(np.mean(scores)) if scores else 0.0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="yolo_pipeline --dump-dir 生成的目录")
    ap.add_argument("--truth", action="store_true")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--save-variants", action="store_true")
    args = ap.parse_args()

    rules = load_rules()
    d = Path(args.dir)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta.sort(key=lambda m: m["x"])
    print(f"[ocr] {d.name}: {len(meta)} 本，三路投票（orig / clahe / zoom）")

    ocr = build_ocr()
    t0 = time.time()
    rows = []
    for m in meta:
        i = m["idx"]
        p = d / f"{i:02d}.png"
        crop = imread_u(p) if p.exists() else None
        if crop is None or crop.size == 0:
            print(f"  [{i:02d}] 缺图")
            continue

        votes = {}
        detail = []
        for tag, img in make_variants(crop):
            if args.save_variants:
                outp = d / "variants" / f"{i:02d}_{tag}.png"
                outp.parent.mkdir(parents=True, exist_ok=True)
                cv2.imencode(".png", img)[1].tofile(str(outp))
            try:
                toks, sc = ocr_tokens(ocr, img)
            except Exception as e:                     # noqa: BLE001
                detail.append((tag, 0.0, [], str(e)[:40]))
                continue
            picked = rules.pick_class_cutter(toks)
            key = (picked["cls"], picked["cutter"])
            votes.setdefault(key, []).append(sc)
            detail.append((tag, sc, toks, rules.compose(picked)))

        if not votes:
            print(f"  [{i:02d}] 三路全失败")
            continue
        # 票数优先，同票取该组合的最高分
        best_key, best_v = max(votes.items(),
                               key=lambda kv: (len(kv[1]), max(kv[1])))
        n_vote = len(best_v)
        call_no = "/".join([x for x in best_key if x]) if any(best_key) else ""
        agree = f"{n_vote}/3"
        print(f"  [{i:02d}] x={m['x']:7.1f} det={m['conf']:.2f} 票={agree} "
              f"{call_no or '—':<18} | "
              + " ; ".join(f"{t}:{c or '—'}" for t, _, _, c in
                           [(x[0], x[1], x[2], x[3]) for x in detail]))
        rows.append({"idx": i, "x": m["x"], "conf": m["conf"], "call_no": call_no,
                     "votes": agree, "n_vote": n_vote,
                     "cls": best_key[0], "cutter": best_key[1],
                     "detail": [{"tag": t, "score": round(s, 3), "texts": tk, "picked": c}
                                for t, s, tk, c in detail]})

    n_full = sum(1 for r in rows if r["cls"] and r["cutter"])
    print(f"\n[ocr] {len(rows)} 本，索书号两段齐全 {n_full} 本，"
          f"耗时 {time.time()-t0:.1f}s")

    if args.truth and TRUTH_PATH.exists():
        truth = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
        tb = truth.get("books") or []
        tp = [rules.norm_callno(b["call_no"]) for b in tb if b.get("call_no")]
        pp = [rules.norm_callno(r["call_no"]) for r in rows if r["call_no"]]
        inter = Counter(pp) & Counter(tp)
        hit = sum(inter.values())
        print(f"[eval] 真值 {len(tp)} / 预测 {len(pp)} → **一字不差 {hit} 本 = "
              f"{hit/max(len(tp),1)*100:.1f}%**")
        miss = Counter(tp) - Counter(pp)
        extra = Counter(pp) - Counter(tp)
        if miss:
            print(f"[eval] 漏/错 {sum(miss.values())}: {list(miss.elements())[:10]}")
        if extra:
            print(f"[eval] 多出 {sum(extra.values())}: {list(extra.elements())[:10]}")

    out = Path(args.json_out) if args.json_out else (d / "ocr_vote.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ocr] 明细 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
