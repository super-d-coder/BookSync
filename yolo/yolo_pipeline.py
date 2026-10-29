# -*- coding: utf-8 -*-
"""YOLO 分割 → 逐本裁图 → 逐本 OCR → 索书号。**对标并取代 reader2 的整带方案。**

为什么要换策略（这是主人 2026-10-29 点出来的）：
  reader2 那套是「没有可靠分割器」时的妥协：整条带 OCR 出所有文本块，再靠
  `x` 聚类 + 两列 DP 配对猜「哪些文字属于同一本书」。所以它需要三路投票、
  重叠分段、复本对齐、种次号反推 —— **全是为了弥补"不知道边界在哪"**。

  有了 YOLO mask，边界的答案直接就有了：
    · 一本书一个 mask → 掩码置黑（邻书像素变黑，天然不串味）→ 裁包围盒
    · 一张 crop 里只有这本书的 1~2 行文字 → **不需要配对，不需要聚类**
    · crop 已放大到宽度 ≥640 → **不需要三路投票**
  所以这里**不用** reader2 的 build.py / correct.py，只用它的文字规则（rules.py）。

流程照 `ref_senior/book_ocr.py`（学长那套实测有效）：
  mask → crop_mask（掩码置黑）→ PCA 主轴转正 → 竖脊顺时针 90° →
  放大到宽 640 → LAB-CLAHE → 加 12px 白边 → PaddleOCR
  然后 pick_class_cutter 从这一本的文本里挑出分类号/种次号。

用法：
  PY=_archive/.../python.exe
  "$PY" _archive/yolo/yolo_pipeline.py --image data/book/1处理.jpg \
      --weights _archive/old/models/best_senior.pt --imgsz 1280 --save-crops

  # 和真值对比（只看 1处理.jpg 有真值）
  "$PY" _archive/yolo/yolo_pipeline.py --image data/book/1处理.jpg --truth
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
    """按路径加载 reader2 的 rules.py —— 它是冻结的参考实现，只读不改。"""
    if not RULES_PATH.exists():
        raise SystemExit(f"找不到 rules.py：{RULES_PATH}")
    spec = importlib.util.spec_from_file_location("r2rules", RULES_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── 读写图：绕开 cv2 的中文路径限制 ──────────────────────────
def imread_u(p):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p: Path, im):
    p.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(p.suffix or ".png", im)
    if ok:
        p.write_bytes(buf.tobytes())


# ── 切割 / 转正 / OCR（照学长 book_ocr.py） ──────────────────
def crop_mask(bgr, pts):
    """掩码抠图 + 包围盒裁剪。**掩码外置黑 = 邻书文字不会蹭进来**，这是关键。"""
    m = np.zeros(bgr.shape[:2], np.uint8)
    cv2.fillPoly(m, [pts], 255)
    x, y, w, h = cv2.boundingRect(pts)
    return cv2.bitwise_and(bgr, bgr, mask=m)[y:y + h, x:x + w]


def deskew_angle(pts, portrait: bool) -> float:
    p = pts.astype(np.float64)
    p -= p.mean(axis=0)
    _, evecs = np.linalg.eigh(np.cov(p.T))
    v = evecs[:, -1]
    if portrait:
        if v[1] < 0:
            v = -v
        return -np.degrees(np.arctan2(v[0], v[1]))
    if v[0] < 0:
        v = -v
    return np.degrees(np.arctan2(v[1], v[0]))


def rotate_bound(img, angle_deg):
    h, w = img.shape[:2]
    c = (w / 2.0, h / 2.0)
    M = cv2.getRotationMatrix2D(c, angle_deg, 1.0)
    cos, sin = abs(M[0, 0]), abs(M[0, 1])
    nw, nh = int(h * sin + w * cos) + 1, int(h * cos + w * sin) + 1
    M[0, 2] += nw / 2.0 - c[0]
    M[1, 2] += nh / 2.0 - c[1]
    return cv2.warpAffine(img, M, (nw, nh), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))


def prepare_for_ocr(crop, deskew_deg, portrait, min_width=640, enhance=True):
    """竖脊 → 横排。放大这一步是核弹级的：书标字高从 44px 变 220px。"""
    if abs(deskew_deg) > 0.3:
        crop = rotate_bound(crop, deskew_deg)
    if portrait:
        crop = cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
    if crop.shape[1] < min_width:
        f = min(6.0, min_width / max(crop.shape[1], 1))
        crop = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    if enhance:
        lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        crop = cv2.cvtColor(cv2.merge((cv2.createCLAHE(2.0, (8, 8)).apply(l), a, b)),
                            cv2.COLOR_LAB2BGR)
    if crop.shape[0] < 40:
        crop = cv2.copyMakeBorder(crop, 0, 40 - crop.shape[0], 0, 0,
                                  cv2.BORDER_CONSTANT, value=(255, 255, 255))
    return cv2.copyMakeBorder(crop, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def build_ocr(lang="ch"):
    from paddleocr import PaddleOCR
    for kw in ({"use_textline_orientation": True, "enable_mkldnn": False,
                "use_doc_orientation_classify": False, "use_doc_unwarping": False},
               {"use_textline_orientation": True, "enable_mkldnn": False}):
        try:
            return PaddleOCR(lang=lang, **kw)
        except (TypeError, ValueError):
            continue
    return PaddleOCR(lang=lang)


def ocr_once(ocr, img):
    """返回 [(text, score, x_center)]，按 x 排序。"""
    page = ocr.predict(img)[0]
    d = page if isinstance(page, dict) else {}
    texts = list(d.get("rec_texts") or [])
    scores = list(d.get("rec_scores") or [])
    polys = d.get("rec_polys") or []
    items = []
    for t, s, p in zip(texts, scores, polys):
        arr = np.array(p, dtype=np.float32)
        items.append((str(t), float(s), float(np.mean(arr[:, 0]))))
    return items


def ocr_with_flip(ocr, img):
    """一次不够 0.85 就把图转 180° 再读，取均分高的那组（照学长）。"""
    items = ocr_once(ocr, img)
    mean = np.mean([s for _, s, _ in items]) if items else 0.0
    if mean < 0.85:
        alt = ocr_once(ocr, cv2.rotate(img, cv2.ROTATE_180))
        if alt and (np.mean([s for _, s, _ in alt]) > mean):
            return alt
    return items


def dedupe(items, ov_thresh=0.70):
    """合并「同一本书被检出多次」的掩码。

    实测（2026-10-29，best_senior 在 1处理.jpg 上）：39 个 mask 里至少 10 个是重复 ——
    同一本书常被切成「整本 / 上半 / 下半」几个框，比如 x=1661/1772/1793 都是《走进艺术》。

    ⚠ 判据必须是 **x 区间重合度**，不能用「中心距离」：
    第一版用中心距 < 0.55×宽，把《走进艺术》两本、《秧歌》两本、《舞龙舞狮》两本
    都误合了（真值里它们本来就是各两本，是复本），正确率从 62.5% 掉到 37.5%。
    真·相邻两本书的 x 区间几乎不重合；重复检测的 x 区间会大面积重合 —— 这才是分界。
    """
    order = np.argsort([-it[1] for it in items])          # 置信度高的优先保留
    kept = []
    for i in order:
        pts, _ = items[i]
        xi1, xi2 = float(pts[:, 0].min()), float(pts[:, 0].max())
        yi1, yi2 = float(pts[:, 1].min()), float(pts[:, 1].max())
        wi = xi2 - xi1
        dup = False
        for j in kept:
            q = items[j][0]
            xj1, xj2 = float(q[:, 0].min()), float(q[:, 0].max())
            yj1, yj2 = float(q[:, 1].min()), float(q[:, 1].max())
            wj = xj2 - xj1
            ov = (min(xi2, xj2) - max(xi1, xj1)) / max(min(wi, wj), 1e-6)
            dy = min(yi2, yj2) - max(yi1, yj1)
            if ov > ov_thresh and dy > 0.45 * min(yi2 - yi1, yj2 - yj1):
                dup = True
                break
        if not dup:
            kept.append(i)
    return [items[i] for i in kept]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--weights", required=True)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--imgsz", type=int, default=1280)
    ap.add_argument("--min-area", type=int, default=200)
    ap.add_argument("--dedupe", type=float, default=0.55,
                    help="重复检测合并阈值（中心x差 / 较窄框宽）；>=1 关闭")
    ap.add_argument("--iou", type=float, default=0.5, help="YOLO NMS IoU")
    ap.add_argument("--save-crops", action="store_true")
    ap.add_argument("--no-enhance", action="store_true")
    ap.add_argument("--truth", action="store_true", help="与 data/truth/34B-5-2 对比")
    ap.add_argument("--json-out", default=None)
    # ── 「YOLO 定边界 → 另起进程用 GPU 投票读数」模式 ──
    ap.add_argument("--dump-dir", default=None,
                    help="把每本书的裁图 + meta.json 存到这里，本进程不做 OCR。"
                         "配合 paddle-gpu venv 里的 ocr_vote.py 用 —— 那个 venv 没有 torch，"
                         "而 default venv 的 paddleocr 是 CPU 版（32 本要 286 秒）。")
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args()

    from ultralytics import YOLO
    rules = load_rules()

    bgr = imread_u(args.image)
    if bgr is None:
        raise SystemExit(f"读不到图：{args.image}")
    H, W = bgr.shape[:2]

    t0 = time.time()
    r = YOLO(args.weights).predict(bgr, conf=args.conf, iou=args.iou,
                                   imgsz=args.imgsz, verbose=False)[0]
    if r.masks is None or r.boxes is None or len(r.boxes) == 0:
        raise SystemExit("没检测到书")
    xyn = r.masks.xyn
    confs = r.boxes.conf.cpu().numpy()
    polys = [(p * np.array([W, H])).astype(np.int32) for p in xyn]
    keep = [(p, c) for p, c in zip(polys, confs)
            if cv2.contourArea(p.reshape(-1, 1, 2).astype(np.float32)) >= args.min_area]
    n_raw = len(keep)
    if args.dedupe < 1.0:
        keep = dedupe(keep, ov_thresh=args.dedupe)
    keep.sort(key=lambda pc: float(np.mean(pc[0][:, 0])))       # 从左到右
    print(f"[yolo] {Path(args.image).name} {W}x{H} → {n_raw} 个 mask，"
          f"去重后 {len(keep)} 本 (conf>={args.conf}, dedupe={args.dedupe})  "
          f"用时 {time.time()-t0:.1f}s")

    ocr = None if (args.no_ocr or args.dump_dir) else build_ocr()
    stem = Path(args.image).stem
    if args.dump_dir:
        dump = Path(args.dump_dir) / stem
        dump.mkdir(parents=True, exist_ok=True)
        meta_path = dump / "meta.json"
    else:
        dump = None
    rows = []
    meta_list = []
    for i, (pts, cf) in enumerate(keep, 1):
        # ★ 这里的关键改动：用 mask 的**矩形包围盒**裁，而不是掩码置黑。
        # 主人 2026-10-29 的定调：YOLO 只负责「这本书的左边界和右边界在哪」，
        # 读数交给原来的多路投票策略。矩形留 5% 横向余量 + 3% 图高纵向余量，
        # 保证书标（贴底、常比书脊窄）不会被切掉。
        x1 = float(pts[:, 0].min()); x2 = float(pts[:, 0].max())
        y1 = float(pts[:, 1].min()); y2 = float(pts[:, 1].max())
        padx = max(4.0, (x2 - x1) * 0.05)
        cx1 = max(0, int(x1 - padx)); cx2 = min(W, int(x2 + padx))
        # ★ 纵向只取书脊**底部一段**，不是整条书脊。
        # 实测（2026-10-29）：整条裁 → 127x1266，转 90° 后字高只有 **15px**
        # （书脊只有约 127px 宽，书标竖排两列各占 ~15px），OCR 读不出；
        # reader2 书标带的字高是 44.5px，差 3 倍。
        # 底部 20% 图高 ≈ 486px，正好覆盖书标带（实测 y=[1822,2250]，占 17.6%），
        # 转 90° 后放大到宽 1600，字高约 45px，回到 reader2 同一档。
        pady = H * 0.03
        cy2 = min(H, int(y2 + pady))
        cy1 = max(0, int(cy2 - H * 0.20))
        rect = bgr[cy1:cy2, cx1:cx2]

        if dump is not None and rect.size:
            imwrite_u(dump / f"{i:02d}.png", rect)
            meta_list.append({"idx": i, "x": round((x1 + x2) / 2, 1), "conf": round(float(cf), 3),
                              "box": [cx1, cy1, cx2, cy2]})

        if ocr is None:                     # --dump-dir / --no-ocr：只裁图不读数
            print(f"  [{i:02d}] x={(x1+x2)/2:7.1f} det={cf:.2f} "
                  f"裁 {rect.shape[1]}x{rect.shape[0]}")
            continue

        crop = crop_mask(bgr, pts)
        if crop.size == 0:
            continue
        portrait = crop.shape[0] >= crop.shape[1]
        deg = deskew_angle(pts, portrait)
        page = prepare_for_ocr(crop, deg, portrait, enhance=not args.no_enhance)
        if args.save_crops:
            imwrite_u(ROOT / "crops" / stem / f"{i:02d}.png", page)

        items = ocr_with_flip(ocr, page)
        texts = [t for t, _, _ in items]
        picked = rules.pick_class_cutter(texts)
        call_no = rules.compose(picked)
        ocr_sc = float(np.mean([s for _, s, _ in items])) if items else 0.0
        xc = float(np.mean(pts[:, 0]))
        rows.append({"idx": i, "x": round(xc, 1), "conf": round(float(cf), 3),
                     "call_no": call_no, "cls": picked["cls"], "cutter": picked["cutter"],
                     "complete": picked["complete"], "flags": picked["flags"],
                     "ocr_score": round(ocr_sc, 3), "texts": texts,
                     "crop_wh": [int(page.shape[1]), int(page.shape[0])]})
        print(f"  [{i:02d}] x={xc:7.1f} det={cf:.2f} ocr={ocr_sc:.2f} "
              f"{call_no or '—':<16} {' '.join(texts)[:60]}")

    n_complete = sum(1 for r_ in rows if r_["complete"])
    print(f"\n[yolo] 共 {len(rows)} 本，索书号完整 {n_complete} 本，"
          f"耗时 {time.time()-t0:.1f}s")

    if dump is not None:
        meta_path.write_text(json.dumps(meta_list, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        print(f"[yolo] 裁图 {len(meta_list)} 本 → {dump}")
        print(f"[yolo] 下一步（GPU OCR + 三路投票）：\n"
              f'  "C:/Users/li119/.workbuddy/binaries/python/envs/paddle-gpu/Scripts/python.exe" '
              f'_archive/yolo/ocr_vote.py --dir "{dump}" --truth')
        return 0

    if args.truth and TRUTH_PATH.exists():
        truth = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
        tbooks = truth.get("books") or []
        truth_pairs = [rules.norm_callno(b["call_no"]) for b in tbooks if b.get("call_no")]
        pred_pairs = [rules.norm_callno(r_["call_no"]) for r_ in rows if r_["call_no"]]
        inter = Counter(pred_pairs) & Counter(truth_pairs)
        hit = sum(inter.values())
        print(f"[eval] 真值 {len(truth_pairs)} 本 / 预测 {len(pred_pairs)} 本 / "
              f"**一字不差 {hit} 本 = {hit/len(truth_pairs)*100:.1f}%**")
        missing = Counter(truth_pairs) - Counter(pred_pairs)
        extra = Counter(pred_pairs) - Counter(truth_pairs)
        if missing:
            print(f"[eval] 漏/错 {sum(missing.values())}：{list(missing.elements())[:8]}")
        if extra:
            print(f"[eval] 多出 {sum(extra.values())}：{list(extra.elements())[:8]}")

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[yolo] 明细 → {out_p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
