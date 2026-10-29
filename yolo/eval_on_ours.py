# -*- coding: utf-8 -*-
"""在「我们自己的图」上评估一个书脊分割模型 —— 不看 mAP，看能不能用。

为什么不用 mAP：
  这个项目的失败模式不是"框偏了一点"，而是"两个框叠在一起"。
  mAP 0.8 的模型完全可能把 32 本书框成 37 个互相重叠的框，那样一点用都没有
  （实测证据：models/best_senior.pt 在 1处理.jpg 上 37 框、相邻重叠 30/36）。

所以这里算四个硬指标：
  n_boxes          检出框数。1处理.jpg 真值 32 本，落在 32±2 才算能计数。
  overlap_any      按 x 排序后，相邻两框 x 区间有交集的比例。越低越好。
  overlap_gt10     交集 / 较窄框宽度 > 10% 的比例。这才是"真的叠在一起"。
  width_med        框宽中位数（px）。书脊宽度应在 100~260px（4470px 宽的图）。

用法：
  python _archive/yolo/eval_on_ours.py --weights <best.pt>
  python _archive/yolo/eval_on_ours.py --weights A.pt --weights B.pt --conf 0.25 0.4
  python _archive/yolo/eval_on_ours.py --weights <best.pt> --imgsz 1280 --save-overlay
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
PROJ = ROOT.parent.parent
BOOK_DIR = PROJ / "data" / "book"
OUT_DIR = ROOT / "eval"

# 我们自己这批图的真值（只有 1处理/1.jpg 那一格有人工真值）
TRUTH = {
    "1处理.jpg": 32,
    "1.jpg": 32,
}


def imread_unicode(path: Path) -> np.ndarray | None:
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def imwrite_unicode(path: Path, im: np.ndarray) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix if path.suffix else ".jpg"
    ok, buf = cv2.imencode(ext, im, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        return False
    buf.tofile(str(path))
    return True


def box_stats(xyxy: np.ndarray) -> dict:
    """xyxy: (N,4) 按 x 排好序。"""
    n = len(xyxy)
    out = {"n": n, "overlap_any": None, "overlap_gt10": None,
           "width_med": None, "width_min": None, "width_max": None,
           "center_gap_med": None, "nested": 0}
    if n == 0:
        return out
    w = xyxy[:, 2] - xyxy[:, 0]
    out.update(width_med=float(np.median(w)), width_min=float(w.min()),
               width_max=float(w.max()))

    any_ov = 0
    gt10 = 0
    nested = 0
    pairs = 0
    ratios: list[float] = []      # 2D 真相交时的 x 交叠比（交集宽 / 较窄框宽）
    ious: list[float] = []
    for i in range(n - 1):
        a, b = xyxy[i], xyxy[i + 1]
        iw = min(a[2], b[2]) - max(a[0], b[0])
        ih = min(a[3], b[3]) - max(a[1], b[1])
        pairs += 1
        # ★ 必须同时看 y：只比 x 会把「上下错开、根本不在同一层」的两个框也算成重叠。
        # 这是上一版指标最大的坑，会把 0.2 的真实重叠报成 0.8。
        if iw > 0 and ih > 0:
            any_ov += 1
            r = iw / max(1e-6, min(a[2] - a[0], b[2] - b[0]))
            ratios.append(float(r))
            if r > 0.10:
                gt10 += 1
            inter = iw * ih
            union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
            ious.append(float(inter / max(union, 1e-6)))
        # 包含关系：一个框的 x 区间几乎包住另一个
        if (a[0] <= b[0] + 2 and a[2] >= b[2] - 2) or (b[0] <= a[0] + 2 and b[2] >= a[2] - 2):
            nested += 1
    out["overlap_any"] = round(any_ov / pairs, 3) if pairs else None
    out["overlap_gt10"] = round(gt10 / pairs, 3) if pairs else None
    out["nested"] = nested
    out["xratio_med"] = round(float(np.median(ratios)), 3) if ratios else 0.0
    out["xratio_p90"] = round(float(np.percentile(ratios, 90)), 3) if ratios else 0.0
    out["iou2d_med"] = round(float(np.median(ious)), 3) if ious else 0.0

    centers = (xyxy[:, 0] + xyxy[:, 2]) / 2
    if n >= 2:
        out["center_gap_med"] = float(np.median(np.diff(centers)))
    return out


def draw(xyxy: np.ndarray, confs: np.ndarray, image: np.ndarray, title: str) -> np.ndarray:
    vis = image.copy()
    for i, ((x1, y1, x2, y2), c) in enumerate(zip(xyxy, confs)):
        # 交替颜色，方便肉眼数相邻框有没有叠
        color = (0, 200, 0) if i % 2 == 0 else (0, 120, 255)
        cv2.rectangle(vis, (int(x1), int(y1)), (int(x2), int(y2)), color, 4)
        cv2.putText(vis, f"{i+1}", (int(x1) + 4, int(y1) + 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, color, 2, cv2.LINE_AA)
    cv2.putText(vis, title, (16, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3, cv2.LINE_AA)
    return vis


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--weights", action="append", required=True, help="可给多个做对比")
    ap.add_argument("--imgsz", type=int, default=1024)
    ap.add_argument("--conf", type=float, nargs="+", default=[0.25, 0.40])
    ap.add_argument("--iou", type=float, default=0.5, help="NMS IoU；调低会压掉重叠框")
    ap.add_argument("--images", nargs="*", default=None, help="默认跑 data/book 下的 *处理.jpg + 1..5.jpg")
    ap.add_argument("--dir", action="append", default=None,
                    help="按目录取图（可多次）。用于真实域测试集，如百度网盘那 425 张")
    ap.add_argument("--limit", type=int, default=None, help="每个目录最多取多少张（快速试）")
    ap.add_argument("--summary-only", action="store_true", help="只输出聚合统计，不逐张列")
    ap.add_argument("--save-overlay", action="store_true")
    ap.add_argument("--max-side", type=int, default=1600, help="overlay 缩放后长边（只为看图）")
    args = ap.parse_args()

    from ultralytics import YOLO

    if args.dir:
        images = []
        for d in args.dir:
            dp = Path(d)
            got = sorted([p for p in dp.glob("*") if p.suffix.lower() in
                          {".jpg", ".jpeg", ".png", ".bmp"}])
            if args.limit:
                got = got[:args.limit]
            images += got
            print(f"[eval] {dp} → {len(got)} 张")
    elif args.images:
        images = [Path(p) for p in args.images]
    else:
        images = sorted(BOOK_DIR.glob("*处理.jpg")) + sorted(BOOK_DIR.glob("[1-5].jpg"))
    if not images:
        raise SystemExit(f"没找到图：{BOOK_DIR}")

    stamp = time.strftime("%m%d_%H%M%S")
    out_dir = OUT_DIR / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    all_rows = []
    for wpath in args.weights:
        model = YOLO(wpath)
        tag = Path(wpath).parent.parent.name if Path(wpath).parent.name == "weights" else Path(wpath).stem
        for conf in args.conf:
            for img in images:
                im = imread_unicode(img)
                if im is None:
                    print(f"  跳过（读不动）：{img}")
                    continue
                t0 = time.time()
                r = model.predict(str(img), imgsz=args.imgsz, conf=conf, iou=args.iou,
                                  verbose=False, device=0)[0]
                ms = (time.time() - t0) * 1000
                xy = r.boxes.xyxy.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0, 4))
                cf = r.boxes.conf.cpu().numpy() if r.boxes is not None and len(r.boxes) else np.zeros((0,))
                if len(xy):
                    order = np.argsort(xy[:, 0])
                    xy, cf = xy[order], cf[order]
                st = box_stats(xy)
                row = {
                    "weights": str(wpath), "tag": tag, "conf": conf, "image": img.name,
                    "size": f"{im.shape[1]}x{im.shape[0]}",
                    "n_boxes": st["n"],
                    "truth": TRUTH.get(img.name),
                    "overlap_any": st["overlap_any"],
                    "overlap_gt10": st["overlap_gt10"],
                    "xratio_med": st.get("xratio_med"),
                    "xratio_p90": st.get("xratio_p90"),
                    "iou2d_med": st.get("iou2d_med"),
                    "width_med": round(st["width_med"], 1) if st["width_med"] else None,
                    # 相对宽度 = 框宽 / 图宽。跨不同分辨率的图比较必须用它，
                    # 我们的图 4470px、百度网盘那批 1920px，绝对像素没有可比性。
                    "width_rel": round(st["width_med"] / im.shape[1], 4) if st["width_med"] else None,
                    "center_gap_med": round(st["center_gap_med"], 1) if st["center_gap_med"] else None,
                    "nested": st["nested"],
                    "ms": round(ms),
                }
                all_rows.append(row)
                if args.save_overlay:
                    vis = draw(xy, cf, im, f"{tag} conf={conf} n={st['n']}")
                    h, w = vis.shape[:2]
                    s = args.max_side / max(h, w)
                    if s < 1:
                        vis = cv2.resize(vis, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
                    imwrite_unicode(out_dir / f"{tag}_c{conf}_{img.stem}.jpg", vis)

    # ── 输出 ──
    if args.summary_only:
        agg: dict[tuple[str, float], list[dict]] = {}
        for r in all_rows:
            agg.setdefault((r["tag"], r["conf"]), []).append(r)
        print(f"\n{'权重':<20}{'conf':<6}{'图数':>5}{'框数中位':>9}{'重叠率均值':>11}"
              f"{'叠>10%均值':>12}{'相对宽中位':>11}{'ms/图':>8}")
        print("-" * 84)
        for (tag, conf), rs in agg.items():
            n = len(rs)
            nb = [r["n_boxes"] for r in rs]
            oa = [r["overlap_any"] for r in rs if r["overlap_any"] is not None]
            og = [r["overlap_gt10"] for r in rs if r["overlap_gt10"] is not None]
            wr = [r["width_rel"] for r in rs if r["width_rel"] is not None]
            ms = [r["ms"] for r in rs]
            f1 = lambda v: f"{sum(v)/len(v):.3f}" if v else "-"        # noqa: E731
            print(f"{tag:<20}{conf:<6}{n:>5}{np.median(nb):>9.0f}{f1(oa):>11}"
                  f"{f1(og):>12}"
                  f"{(f'{np.median(wr):.4f}' if wr else '-'):>11}{np.mean(ms):>8.0f}")
        print(f"\n明细：{out_dir / 'result.json'}")
        print("判读：'叠>10%均值' 是要看的那个数 —— 相邻两个框的 x 交集超过较窄框的 10% 就算叠住。")
        print("      0.10 以下才谈得上逐本 crop；0.3 以上就是又白训一个。")
        return 0

    print()
    hdr = (f"{'权重':<20}{'conf':<6}{'图':<14}{'框数':>4}{'真值':>4}"
           f"{'叠>10%':>7}{'x交叠中位':>9}{'x交叠P90':>9}{'IoU2D中位':>9}{'宽中位':>7}{'ms':>6}")
    print(hdr)
    print("-" * 100)
    for r in all_rows:
        print(f"{r['tag']:<20}{r['conf']:<6}{r['image'][:13]:<14}"
              f"{r['n_boxes']:>4}{str(r['truth'] or '-'):>4}"
              f"{str(r['overlap_gt10']):>7}{str(r['xratio_med']):>9}{str(r['xratio_p90']):>9}"
              f"{str(r['iou2d_med']):>9}{str(r['width_med']):>7}{r['ms']:>6}")

    (out_dir / "result.json").write_text(
        json.dumps(all_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细：{out_dir / 'result.json'}")
    if args.save_overlay:
        print(f"叠加图：{out_dir}")

    # ── 判定 ──
    print("\n验收标准（1处理.jpg / 1.jpg，conf=%.2f）：" % args.conf[0])
    for r in all_rows:
        if r["conf"] != args.conf[0] or r["truth"] is None:
            continue
        ok_n = abs(r["n_boxes"] - r["truth"]) <= 2
        ok_ov = (r["overlap_gt10"] or 1.0) < 0.10
        verdict = "可用" if (ok_n and ok_ov) else ("计数可用/分割不可用" if ok_n else "不可用")
        print(f"  {r['tag']:<20}{r['image']:<12} 框数{r['n_boxes']}(真值{r['truth']}) "
              f"叠>10%={r['overlap_gt10']}  → {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
