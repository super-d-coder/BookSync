# -*- coding: utf-8 -*-
"""分割质量分析（按 mask 算，不按框算）。

为什么不能用框：
  斜拍/歪书时，一本书的 mask 是个平行四边形，但它的**外接框**很宽，
  相邻两框必然大面积重叠 —— 框重叠 0.7 不等于"分不开"。
  （25A1-3 框重叠 0.73，肉眼看 mask 其实是分开的，就是这个原因）

这里算三件事：
  1. 标签带（下沿 25% 高度）里，每本书 mask 占的 x 区间 → 相邻有没有缝/压
  2. 逐列归属：每个 x 列被几个 mask 覆盖（>1 = 归属不清）
  3. 逐对 mask 的 2D IoU（真重叠）
并把"标签带归属条"画在图上，肉眼能直接对照。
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


def imread_u(p: Path):
    buf = np.fromfile(str(p), dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if buf.size else None


def imwrite_u(p: Path, im, q: int = 92):
    p.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(p.suffix, im, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if ok:
        buf.tofile(str(p))


PALETTE = [
    (60, 60, 230), (60, 160, 240), (60, 210, 200), (90, 200, 90),
    (200, 200, 70), (230, 160, 60), (230, 100, 110), (190, 90, 200),
    (140, 120, 240), (80, 180, 180), (140, 200, 60), (200, 140, 120),
]


def band_of(mask: np.ndarray, y0: int, y1: int) -> tuple[int, int] | None:
    """mask 在 [y0,y1) 行区间内覆盖的 x 区间。"""
    seg = mask[y0:y1]
    cols = np.where(seg.any(axis=0))[0]
    if len(cols) == 0:
        return None
    return int(cols[0]), int(cols[-1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="+", required=True)
    ap.add_argument("--weights", default="_archive/old/models/best_senior.pt")
    ap.add_argument("--imgsz", type=int, default=1024)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--iou", type=float, default=0.5)
    ap.add_argument("--band", type=float, nargs=2, default=[0.74, 0.95],
                    help="标签带相对高度区间")
    ap.add_argument("--max-side", type=int, default=1900)
    args = ap.parse_args()

    from ultralytics import YOLO

    stamp = time.strftime("%m%d_%H%M%S")
    out_dir = OUT_BASE / f"m_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    model = YOLO(args.weights)
    rows = []

    for img_p in args.images:
        p = Path(img_p)
        im = imread_u(p)
        H, W = im.shape[:2]
        r = model.predict(str(p), imgsz=args.imgsz, conf=args.conf, iou=args.iou,
                          verbose=False, device=0, retina_masks=True)[0]
        mk = r.masks.data.cpu().numpy() if r.masks is not None else np.zeros((0, H, W))
        xy = r.boxes.xyxy.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0, 4))
        sc = r.boxes.conf.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0,))
        if len(xy):
            order = np.argsort(xy[:, 0])
            xy, sc, mk = xy[order], sc[order], mk[order]
        n = len(xy)
        mk_full = np.stack([cv2.resize(m, (W, H), interpolation=cv2.INTER_NEAREST) > 0.5
                            for m in mk]) if n else np.zeros((0, H, W), bool)

        y0, y1 = int(H * args.band[0]), int(H * args.band[1])

        # ── 1. 标签带 x 区间 ──
        spans = []
        for i in range(n):
            b = band_of(mk_full[i], y0, y1)
            spans.append(b)
        # 按标签带左沿重排（比按框左沿更贴真实顺序）
        idx = sorted(range(n), key=lambda i: (spans[i][0] if spans[i] else 10 ** 9))

        # ── 2. 逐列归属 ──
        owner = np.full(W, -1, dtype=np.int32)
        multi = np.zeros(W, dtype=np.int32)
        for i in range(n):
            band = mk_full[i, y0:y1]
            cols = band.any(axis=0)
            multi += cols.astype(np.int32)
            owner = np.where((owner < 0) & cols, i, owner)
        n_cols_covered = int((multi > 0).sum())
        n_multi = int((multi > 1).sum())

        # ── 3. 逐对 mask IoU ──
        ious = []
        for a in range(n - 1):
            for b in range(a + 1, min(a + 3, n)):
                inter = np.logical_and(mk_full[a], mk_full[b]).sum()
                if inter:
                    union = np.logical_or(mk_full[a], mk_full[b]).sum()
                    ious.append(round(float(inter / union), 3))

        # ── 画：原图 + mask 轮廓 + 标签带竖线 + 归属条 ──
        vis = im.copy()
        for i in range(n):
            mm = mk_full[i].astype(np.uint8)
            cnts, _ = cv2.findContours(mm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(vis, cnts, -1, PALETTE[i % len(PALETTE)], 2)
        # 标签带左右边界
        cv2.line(vis, (0, y0), (W - 1, y0), (0, 255, 255), 2)
        cv2.line(vis, (0, y1), (W - 1, y1), (0, 255, 255), 2)
        # 每个 mask 在标签带的左右沿
        for i in range(n):
            if spans[i] is None:
                continue
            a, b = spans[i]
            col = PALETTE[i % len(PALETTE)]
            cv2.line(vis, (a, y0), (a, y1), col, 2)
            cv2.line(vis, (b, y0), (b, y1), col, 2)
            cv2.putText(vis, str(i + 1), ((a + b) // 2 - 8, y0 - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(vis, str(i + 1), ((a + b) // 2 - 8, y0 - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 1, cv2.LINE_AA)

        # 底部归属条：每列用自己所属 mask 的颜色；双归属画白
        strip_h = 26
        strip = np.zeros((strip_h, W, 3), np.uint8)
        for x in range(W):
            if multi[x] == 0:
                strip[:, x] = (40, 40, 40)
            elif multi[x] > 1:
                strip[:, x] = (255, 255, 255)
            else:
                strip[:, x] = PALETTE[owner[x] % len(PALETTE)]
        vis = np.vstack([vis, strip])

        h, w = vis.shape[:2]
        s = args.max_side / max(h, w)
        if s < 1:
            vis = cv2.resize(vis, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        imwrite_u(out_dir / f"{p.stem}_analysis.jpg", vis)

        rows.append({
            "image": p.name, "size": f"{W}x{H}", "n_masks": n,
            "band": [round(y0 / H, 3), round(y1 / H, 3)],
            "band_px": [y0, y1],
            "mean_conf": round(float(sc.mean()), 3) if n else None,
            "min_conf": round(float(sc.min()), 3) if n else None,
            "cols_covered": n_cols_covered,
            "cols_conflict": n_multi,
            "conflict_rate": round(n_multi / max(n_cols_covered, 1), 3),
            "pair_iou": sorted(ious, reverse=True)[:8],
            "spans": [[i + 1, spans[i]] for i in range(n)],
        })

        print(f"\n=== {p.name} ({W}x{H})  mask={n}  conf 均 {sc.mean():.2f}/最小 {sc.min():.2f}"
              if n else f"\n=== {p.name} 无 mask")
        if n:
            print(f"标签带 y={y0}~{y1}: 被覆盖列 {n_cols_covered}/{W}，"
                  f"多归属列 {n_multi} ({n_multi / max(n_cols_covered,1):.1%})")
            print("相邻 mask 2D IoU 最大的几个:", sorted(ious, reverse=True)[:5])
            print("\n按位置排序后的标签带 x 区间（gap<0 表示两本压住）:")
            prev = None
            for k, i in enumerate(idx):
                s_ = spans[i]
                if s_ is None:
                    print(f"  #{i+1} 标签带内无 mask（书可能被挡住）")
                    continue
                gap = "" if prev is None else f"gap={s_[0]-prev:+d}"
                print(f"  {k+1:>2}. mask#{i+1:<3} x=[{s_[0]:>4},{s_[1]:>4}] 宽{s_[1]-s_[0]:>3}  {gap}")
                prev = s_[1]

    def _clean(o):
        if isinstance(o, dict):
            return {k: _clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [_clean(v) for v in o]
        if isinstance(o, np.floating):
            return float(o)
        if isinstance(o, np.integer):
            return int(o)
        return o

    (out_dir / "analysis.json").write_text(
        json.dumps(_clean(rows), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n输出：{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
