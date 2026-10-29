# -*- coding: utf-8 -*-
"""书脊分割探针 —— 只看"分得好不好"，不读字。

目的：给主人肉眼看两件事
  1. 每本书的 mask 边界贴不贴书脊（不是框，是像素级 mask）
  2. 相邻 mask 的 x 区间有没有叠在一起（叠了就说明这本书会被切成两半或吞掉邻居）

输出到 _archive/yolo/seg/<stamp>/：
  *_mask_<setting>.jpg   半透明彩色 mask（每本一个色，按 x 从左到右编号）
  *_box_<setting>.jpg    框 + 编号（看数量和顺序）
  stats.json             每个设置的统计

用法：
  python yolo/seg_probe.py --images data/book/25A3-2.jpg data/book/25A1-3.jpg
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
PROJ = ROOT.parent
OUT_BASE = PROJ / "_archive" / "yolo" / "seg"


def imread_u(path: Path) -> np.ndarray | None:
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def imwrite_u(path: Path, im: np.ndarray, q: int = 90) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(path.suffix, im, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if ok:
        buf.tofile(str(path))


# 每本一个固定色环（BGR），肉眼区分相邻两本用
PALETTE = [
    (60, 60, 230), (60, 160, 240), (60, 210, 200), (90, 200, 90),
    (200, 200, 70), (230, 160, 60), (230, 100, 110), (190, 90, 200),
    (140, 120, 240), (80, 180, 180), (140, 200, 60), (200, 140, 120),
]


def analyze(xyxy: np.ndarray, masks: np.ndarray | None) -> dict:
    n = len(xyxy)
    out = {"n": n, "overlap_gt10": None, "overlap_any": None,
           "width_med": None, "width_min": None, "width_max": None,
           "gap_max": None, "coverage": None,
           "mask_h_med": None, "mask_fill_med": None}
    if n == 0:
        return out
    w = xyxy[:, 2] - xyxy[:, 0]
    out.update(width_med=float(np.median(w)), width_min=float(w.min()),
               width_max=float(w.max()))
    pairs = any_ov = gt10 = 0
    for i in range(n - 1):
        a, b = xyxy[i], xyxy[i + 1]
        iw = min(a[2], b[2]) - max(a[0], b[0])
        ih = min(a[3], b[3]) - max(a[1], b[1])
        pairs += 1
        if iw > 0 and ih > 0:
            any_ov += 1
            if iw / max(1e-6, min(a[2] - a[0], b[2] - b[0])) > 0.10:
                gt10 += 1
    out["overlap_any"] = round(any_ov / pairs, 3) if pairs else 0.0
    out["overlap_gt10"] = round(gt10 / pairs, 3) if pairs else 0.0
    gaps = xyxy[1:, 0] - xyxy[:-1, 2]
    out["gap_max"] = float(np.max(gaps)) if len(gaps) else 0.0
    span = xyxy[:, 2].max() - xyxy[:, 0].min()
    tot_w = float(w.sum())
    out["coverage"] = round(tot_w / max(span, 1e-6), 3)   # 框宽之和 / 覆盖跨度，>1 就是互相叠
    if masks is not None and len(masks):
        hs, fills = [], []
        for m in masks:
            ys, xs = np.where(m > 0.5)
            if len(ys) == 0:
                continue
            hs.append(float(ys.max() - ys.min() + 1))
            box_area = (xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)
            fills.append(float(len(ys) / max(box_area, 1)))
        out["mask_h_med"] = float(np.median(hs)) if hs else None
        out["mask_fill_med"] = round(float(np.median(fills)), 3) if fills else None
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="+", required=True)
    ap.add_argument("--weights", default="_archive/old/models/best_senior.pt")
    ap.add_argument("--imgsz", type=int, nargs="+", default=[640, 1024])
    ap.add_argument("--conf", type=float, nargs="+", default=[0.25])
    ap.add_argument("--iou", type=float, default=0.5)
    ap.add_argument("--max-side", type=int, default=1900, help="overlay 输出长边")
    args = ap.parse_args()

    from ultralytics import YOLO

    stamp = time.strftime("%m%d_%H%M%S")
    out_dir = OUT_BASE / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    model = YOLO(args.weights)
    rows = []

    for img_p in args.images:
        p = Path(img_p)
        im = imread_u(p)
        if im is None:
            print(f"读不动：{p}")
            continue
        H, W = im.shape[:2]
        for sz in args.imgsz:
            for cf in args.conf:
                t0 = time.time()
                r = model.predict(str(p), imgsz=sz, conf=cf, iou=args.iou,
                                  verbose=False, device=0, retina_masks=True)[0]
                ms = (time.time() - t0) * 1000
                xy = r.boxes.xyxy.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0, 4))
                sc = r.boxes.conf.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0,))
                mk = r.masks.data.cpu().numpy() if r.masks is not None else None
                if len(xy):
                    order = np.argsort(xy[:, 0])
                    xy, sc = xy[order], sc[order]
                    if mk is not None:
                        mk = mk[order]
                st = analyze(xy, mk)
                tag = f"{p.stem}_sz{sz}_c{cf:g}"
                st.update(image=p.name, size=f"{W}x{H}", imgsz=sz, conf=cf,
                          ms=round(ms), min_conf=float(sc.min()) if len(sc) else None,
                          mean_conf=round(float(sc.mean()), 3) if len(sc) else None)

                # ── mask 叠加图 ──
                vis = im.copy()
                if mk is not None and len(mk):
                    colors = np.zeros_like(vis, dtype=np.uint8)
                    for i, m in enumerate(mk):
                        mm = cv2.resize(m, (W, H), interpolation=cv2.INTER_NEAREST) > 0.5
                        colors[mm] = PALETTE[i % len(PALETTE)]
                    vis = cv2.addWeighted(vis, 0.55, colors, 0.45, 0)
                    # mask 轮廓，看得清边界贴不贴书脊
                    for i, m in enumerate(mk):
                        mm = (cv2.resize(m, (W, H), interpolation=cv2.INTER_NEAREST) > 0.5).astype(np.uint8)
                        cnts, _ = cv2.findContours(mm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                        cv2.drawContours(vis, cnts, -1, PALETTE[i % len(PALETTE)], 2)
                for i, (x1, y1, x2, y2) in enumerate(xy):
                    cx = int((x1 + x2) / 2)
                    cv2.putText(vis, str(i + 1), (cx - 8, int(y1) + 26),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4, cv2.LINE_AA)
                    cv2.putText(vis, str(i + 1), (cx - 8, int(y1) + 26),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 1, cv2.LINE_AA)
                vis_m = vis

                # ── 框叠加图 ──
                vis_b = im.copy()
                for i, (x1, y1, x2, y2) in enumerate(xy):
                    c = (0, 200, 0) if i % 2 == 0 else (0, 120, 255)
                    cv2.rectangle(vis_b, (int(x1), int(y1)), (int(x2), int(y2)), c, 2)
                    cv2.putText(vis_b, f"{i+1}", (int(x1) + 3, int(y1) + 22),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 3, cv2.LINE_AA)
                    cv2.putText(vis_b, f"{i+1}", (int(x1) + 3, int(y1) + 22),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1, cv2.LINE_AA)

                for vis, kind in ((vis_m, "mask"), (vis_b, "box")):
                    h, w = vis.shape[:2]
                    s = args.max_side / max(h, w)
                    if s < 1:
                        vis = cv2.resize(vis, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
                    imwrite_u(out_dir / f"{tag}_{kind}.jpg", vis)

                rows.append(st)
                print(f"{tag:<28} n={st['n']:>3} 叠>10%={st['overlap_gt10']} "
                      f"覆盖={st['coverage']} 宽中位={st['width_med']:.0f} "
                      f"mask高中位={st['mask_h_med']:.0f} {st['ms']:.0f}ms")

    def _clean(o):
        if isinstance(o, dict):
            return {k: _clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [_clean(v) for v in o]
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        return o

    (out_dir / "stats.json").write_text(
        json.dumps(_clean(rows), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n输出：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
