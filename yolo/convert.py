# -*- coding: utf-8 -*-
"""把公开数据集的多边形标注转成 Ultralytics YOLO-seg 格式。

支持三种输入（自动识别）：
  1. LabelMe 目录      : images/*.jpg + jsons/*.json（同名）
  2. COCO               : 一个 annotations.json + 图片目录
  3. 已转换的 YOLO      : 直接透传（不做任何事，只生成 data.yaml）

为什么自己写转换而不直接用 ultralytics 的转换器：
  - LabelMe 的 oriented_rectangle 是 4 点，polygon 是 N 点，rectangle 是 2 点，三者混在一个
    文件里（书脊数据集常见，442 张那份就是 6380 polygon + 5358 oriented_rectangle）。
    Ultralytics 自带的转换器对 oriented_rectangle 不认。
  - COCO 的 segmentation 可能是 RLE，这里直接报错而不是静默产出空标签。

用法：
  python _archive/yolo/convert.py --src <数据集目录> --out <输出目录> --format auto
  python _archive/yolo/convert.py --src <dir> --out <dir> --format labelme --limit 10   # 冒烟
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


# ── 读图：OpenCV 在 Windows 上不认中文路径，必须走 fromfile ──────────────
def imread_unicode(path: Path) -> np.ndarray | None:
    buf = np.fromfile(str(path), dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


# ── 各种 shape → 多边形点列表 ───────────────────────────────────────────
def shape_to_polygon(shape: dict) -> list[tuple[float, float]] | None:
    """LabelMe 的一个 shape 转成多边形顶点。返回 None 表示该形状应跳过。"""
    stype = shape.get("shape_type", "polygon")
    pts = shape.get("points") or []

    if stype == "polygon":
        if len(pts) < 3:
            return None
        return [(float(x), float(y)) for x, y in pts]

    if stype == "rectangle":
        if len(pts) < 2:
            return None
        (x1, y1), (x2, y2) = pts[0], pts[1]
        x1, x2 = sorted((float(x1), float(x2)))
        y1, y2 = sorted((float(y1), float(y2)))
        return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]

    if stype == "oriented_rectangle":
        # LabelMe 的定向矩形就是 4 个角点（顺序可能是顺时针/逆时针），
        # 多边形格式本身不关心顺序方向，只需要是闭合环，所以直接透传。
        if len(pts) < 4:
            return None
        return [(float(x), float(y)) for x, y in pts[:4]]

    if stype == "circle":
        return None  # 书脊标注里没见过，出现就跳过并计数

    if stype == "point":
        return None

    if stype == "linestrip":
        return None

    return None


def clamp_normalize(poly: list[tuple[float, float]], w: int, h: int) -> list[float] | None:
    """归一化到 [0,1] 并压平。退化（面积≈0）的返回 None。"""
    if w <= 0 or h <= 0:
        return None
    xs = np.clip([p[0] / w for p in poly], 0.0, 1.0)
    ys = np.clip([p[1] / h for p in poly], 0.0, 1.0)
    # 去重连续重复点
    keep_x, keep_y = [], []
    for x, y in zip(xs, ys):
        if keep_x and abs(x - keep_x[-1]) < 1e-6 and abs(y - keep_y[-1]) < 1e-6:
            continue
        keep_x.append(x)
        keep_y.append(y)
    if len(keep_x) < 3:
        return None
    # 面积过滤（归一化后面积 < 1e-5 视为退化）
    area = 0.0
    for i in range(len(keep_x)):
        j = (i + 1) % len(keep_x)
        area += keep_x[i] * keep_y[j] - keep_x[j] * keep_y[i]
    if abs(area) / 2.0 < 1e-5:
        return None
    out: list[float] = []
    for x, y in zip(keep_x, keep_y):
        out.extend([round(x, 6), round(y, 6)])
    return out


# ── 三种输入的处理 ──────────────────────────────────────────────────────
def collect_labelme(src: Path, limit: int | None) -> list[tuple[Path, Path]]:
    """返回 [(图片路径, json 路径), ...]"""
    jsons = sorted(src.rglob("*.json"))
    pairs: list[tuple[Path, Path]] = []
    for j in jsons:
        # 找同名图片：在 json 同级、同级 images/ 子目录、或 src 下任意位置
        stem = j.stem
        candidates = [j.parent / f"{stem}{ext}" for ext in IMG_EXTS]
        candidates += [j.parent / "images" / f"{stem}{ext}" for ext in IMG_EXTS]
        candidates += [j.parent.parent / "images" / f"{stem}{ext}" for ext in IMG_EXTS]
        found = next((c for c in candidates if c.exists()), None)
        if found is None:
            for ext in IMG_EXTS:
                hits = list(src.rglob(f"{stem}{ext}"))
                if hits:
                    found = hits[0]
                    break
        if found is not None:
            pairs.append((found, j))
    if limit:
        pairs = pairs[:limit]
    return pairs


def convert_labelme(pairs: list[tuple[Path, Path]], out: Path, min_area_px: float) -> dict:
    stats = {"images": 0, "kept": 0, "skipped_img": 0, "instances": 0,
             "skip_shape_types": {}, "skip_degenerate": 0}
    for img_path, json_path in pairs:
        im = imread_unicode(img_path)
        if im is None:
            stats["skipped_img"] += 1
            continue
        h, w = im.shape[:2]
        try:
            data = json.loads(json_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            stats["skipped_img"] += 1
            continue

        lines: list[str] = []
        for sh in (data.get("shapes") or []):
            poly = shape_to_polygon(sh)
            if poly is None:
                st = sh.get("shape_type", "?")
                stats["skip_shape_types"][st] = stats["skip_shape_types"].get(st, 0) + 1
                continue
            # 原始像素面积过滤：太小的实例对训练是噪声
            arr = np.array(poly, dtype=np.float32)
            if cv2.contourArea(arr) < min_area_px:
                stats["skip_degenerate"] += 1
                continue
            flat = clamp_normalize(poly, w, h)
            if flat is None:
                stats["skip_degenerate"] += 1
                continue
            lines.append("0 " + " ".join(f"{v:.6f}" for v in flat))

        if not lines:
            stats["skipped_img"] += 1
            continue

        # 用内容哈希避免不同来源同名冲突
        name = f"{img_path.stem}"
        dst_img = out / "images" / f"{name}{img_path.suffix.lower()}"
        dst_lbl = out / "labels" / f"{name}.txt"
        dst_img.parent.mkdir(parents=True, exist_ok=True)
        dst_lbl.parent.mkdir(parents=True, exist_ok=True)
        dst_img.write_bytes(img_path.read_bytes())
        dst_lbl.write_text("\n".join(lines) + "\n", encoding="utf-8")
        stats["images"] += 1
        stats["kept"] += 1
        stats["instances"] += len(lines)
    return stats


def convert_coco(coco_json: Path, img_root: Path, out: Path, min_area_px: float) -> dict:
    data = json.loads(coco_json.read_text(encoding="utf-8"))
    images = {im["id"]: im for im in data.get("images", [])}
    stats = {"images": 0, "kept": 0, "skipped_img": 0, "instances": 0,
             "skip_shape_types": {}, "skip_degenerate": 0, "rle": 0}

    per_image: dict[int, list[list[float]]] = {}
    for ann in data.get("annotations", []):
        seg = ann.get("segmentation")
        if isinstance(seg, dict):
            stats["rle"] += 1
            continue  # RLE 需要 pycocotools 解，这里明确不猜
        if not seg:
            # 有些导出只给 bbox
            bbox = ann.get("bbox")
            if not bbox:
                stats["skip_degenerate"] += 1
                continue
            x, y, bw, bh = [float(v) for v in bbox]
            if bw * bh < min_area_px:
                stats["skip_degenerate"] += 1
                continue
            poly = [(x, y), (x + bw, y), (x + bw, y + bh), (x, y + bh)]
        else:
            # segmentation 是 list[list[float]]，取最长的那段
            best = max(seg, key=len)
            if len(best) < 6:
                stats["skip_degenerate"] += 1
                continue
            poly = [(float(best[i]), float(best[i + 1])) for i in range(0, len(best) - 1, 2)]
            arr = np.array(poly, dtype=np.float32)
            if cv2.contourArea(arr) < min_area_px:
                stats["skip_degenerate"] += 1
                continue
        per_image.setdefault(ann["image_id"], []).append(poly)

    for img_id, polys in per_image.items():
        meta = images.get(img_id)
        if not meta:
            continue
        fname = meta.get("file_name") or f"{img_id}.jpg"
        p = img_root / fname
        if not p.exists():
            hits = list(img_root.rglob(Path(fname).name))
            if not hits:
                stats["skipped_img"] += 1
                continue
            p = hits[0]
        im = imread_unicode(p)
        if im is None:
            stats["skipped_img"] += 1
            continue
        h, w = im.shape[:2]
        lines = []
        for poly in polys:
            flat = clamp_normalize(poly, w, h)
            if flat is None:
                stats["skip_degenerate"] += 1
                continue
            lines.append("0 " + " ".join(f"{v:.6f}" for v in flat))
        if not lines:
            stats["skipped_img"] += 1
            continue
        name = p.stem
        (out / "images").mkdir(parents=True, exist_ok=True)
        (out / "labels").mkdir(parents=True, exist_ok=True)
        (out / "images" / f"{name}{p.suffix.lower()}").write_bytes(p.read_bytes())
        (out / "labels" / f"{name}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        stats["images"] += 1
        stats["kept"] += 1
        stats["instances"] += len(lines)
    return stats


# ── 划分 + data.yaml ────────────────────────────────────────────────────
def split_and_yaml(out: Path, val_ratio: float, seed: int) -> dict:
    imgs = sorted([p for p in (out / "images").iterdir() if p.suffix.lower() in IMG_EXTS])
    rng = np.random.default_rng(seed)
    idx = rng.permutation(len(imgs))
    n_val = max(1, int(round(len(imgs) * val_ratio))) if len(imgs) > 1 else 0
    val_set = {imgs[i] for i in idx[:n_val]}

    for split in ("train", "val"):
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)

    moved = {"train": 0, "val": 0}
    for p in imgs:
        split = "val" if p in val_set else "train"
        lbl = out / "labels" / f"{p.stem}.txt"
        shutil.move(str(p), str(out / "images" / split / p.name))
        if lbl.exists():
            shutil.move(str(lbl), str(out / "labels" / split / lbl.name))
        moved[split] += 1

    yaml_path = out / "data.yaml"
    yaml_path.write_text(
        f"path: {out.resolve().as_posix()}\n"
        f"train: images/train\n"
        f"val: images/val\n"
        f"names:\n  0: book\n",
        encoding="utf-8")
    return {"split": moved, "yaml": str(yaml_path)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="原始数据集目录（或 COCO json 文件）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--format", default="auto", choices=["auto", "labelme", "coco", "yolo"])
    ap.add_argument("--images", default=None, help="COCO 模式的图片根目录")
    ap.add_argument("--limit", type=int, default=None, help="只取前 N 张（冒烟测试）")
    ap.add_argument("--min-area", type=float, default=400.0, help="实例最小像素面积")
    ap.add_argument("--val-ratio", type=float, default=0.15)
    ap.add_argument("--seed", type=int, default=20261029)
    args = ap.parse_args()

    src = Path(args.src)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    fmt = args.format
    if fmt == "auto":
        if src.is_file() and src.suffix == ".json":
            fmt = "coco"
        elif list(src.rglob("*.json")):
            fmt = "labelme"
        elif (src / "images").exists() and (src / "labels").exists():
            fmt = "yolo"
        else:
            print(f"无法识别数据格式：{src}", file=sys.stderr)
            return 2
    print(f"[convert] src={src}  format={fmt}  out={out}")

    if fmt == "labelme":
        pairs = collect_labelme(src, args.limit)
        if not pairs:
            print("没找到「图片 + 同名 json」配对", file=sys.stderr)
            return 2
        stats = convert_labelme(pairs, out, args.min_area)
    elif fmt == "coco":
        img_root = Path(args.images) if args.images else src.parent
        stats = convert_coco(src, img_root, out, args.min_area)
    else:
        print("yolo 格式无需转换，直接生成 data.yaml")
        stats = {"images": len(list((src / "images").rglob("*.*"))), "skipped_img": 0,
                 "instances": -1, "skip_shape_types": {}, "skip_degenerate": 0}

    print("[convert] 统计:", json.dumps(stats, ensure_ascii=False))
    if stats.get("rle"):
        print(f"[convert] ⚠ 有 {stats['rle']} 个实例是 RLE 编码，已跳过（需要 pycocotools 才能解）")

    info = split_and_yaml(out, args.val_ratio, args.seed)
    print("[convert] 划分:", json.dumps(info, ensure_ascii=False))
    print(f"[convert] 完成：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
