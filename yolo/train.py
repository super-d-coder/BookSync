# -*- coding: utf-8 -*-
"""训练入口。默认参数按 RTX 4060 Laptop 8GB 显存调过。

为什么这些默认值（不是随便填的）：
  imgsz=1024    书脊是窄长目标，640 下一条书脊只有 30~60px 宽，边界根本学不出来。
                实测证据：现有 best_senior.pt 是 50e@640 训的，在 1处理.jpg 上
                相邻框 x 重叠 30/36。分辨率是第一嫌疑。
  batch=4       8GB 上 1024 + seg 的实测上限（batch=8 会 OOM）。用 nbs=64 自动累积梯度。
  copy_paste    实例分割专用增强，把实例抠出来贴到别的图上 —— 对「书脊都是同一个样子」
                这种低多样性数据特别有效。
  close_mosaic  最后 10 轮关掉 mosaic。mosaic 会让书脊被拼到奇怪位置，收尾必须关。
  patience=30   442~1800 张量级，30 轮不涨就停，别硬烧。

用法：
  python _archive/yolo/train.py --data <data.yaml>                     # 正式训练
  python _archive/yolo/train.py --data <data.yaml> --epochs 5 --name smoke   # 冒烟
  python _archive/yolo/train.py --data <data.yaml> --model yolo11n-seg.pt --imgsz 768
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEIGHTS_DIR = ROOT / "weights"
HF_MIRROR = "https://hf-mirror.com/Ultralytics/YOLO11/resolve/main"


def ensure_weight(name: str, auto_fetch: bool) -> str:
    """返回可用的权重路径。本地没有就从 hf-mirror 拉（GitHub 原站在本机不可达）。"""
    if "/" in name or "\\" in name:
        p = Path(name)
        if not p.exists():
            raise SystemExit(f"权重不存在：{p}")
        return str(p)
    if not name.endswith(".pt"):
        return name  # 让 ultralytics 自己按 yaml 建模型（从头训）
    WEIGHTS_DIR.mkdir(parents=True, exist_ok=True)
    local = WEIGHTS_DIR / name
    if local.exists() and local.stat().st_size > 1_000_000:
        return str(local)
    if not auto_fetch:
        raise SystemExit(
            f"缺少 {name}。二选一：\n"
            f"  1) 加 --auto-fetch（从 hf-mirror 下，约 100~200 KB/s）\n"
            f"  2) 手动放到 {local}")
    import urllib.request
    url = f"{HF_MIRROR}/{name}"
    print(f"[train] 下载权重 {url}")
    t0 = time.time()
    tmp = local.with_suffix(".part")
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("content-length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                print(f"\r  {got/1e6:.1f}/{total/1e6:.1f} MB", end="", flush=True)
    print(f"\n[train] 用时 {time.time()-t0:.0f}s")
    tmp.replace(local)
    return str(local)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="data.yaml 路径")
    ap.add_argument("--model", default="yolo11s-seg.pt")
    ap.add_argument("--imgsz", type=int, default=1024)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--epochs", type=int, default=150)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--patience", type=int, default=30)
    ap.add_argument("--name", default="spine_s_1024")
    ap.add_argument("--device", default="0")
    ap.add_argument("--auto-fetch", action="store_true")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    data = Path(args.data).resolve()
    if not data.exists():
        raise SystemExit(f"data.yaml 不存在：{data}")

    weight = ensure_weight(args.model, args.auto_fetch)

    import torch
    from ultralytics import YOLO

    if not torch.cuda.is_available():
        raise SystemExit("CUDA 不可用 —— 这台机器上训练会慢到没有意义，先修环境")
    free_gb = torch.cuda.mem_get_info()[0] / 1024 ** 3
    print(f"[train] GPU={torch.cuda.get_device_name(0)}  空闲显存 {free_gb:.1f} GB")
    print(f"[train] model={weight} imgsz={args.imgsz} batch={args.batch} epochs={args.epochs}")

    model = YOLO(weight)
    cfg = dict(
        data=str(data),
        imgsz=args.imgsz,
        batch=args.batch,
        epochs=args.epochs,
        workers=args.workers,
        device=args.device,
        patience=args.patience,
        project=str(ROOT / "runs"),
        name=args.name,
        exist_ok=True,
        resume=args.resume,
        # ── 针对「书脊是窄长目标 + 同类外观高度相似」的增强 ──
        copy_paste=0.3,        # 实例级复制粘贴，seg 专用
        close_mosaic=10,
        degrees=3.0,           # 书架照片基本水平，大角度旋转会制造不存在的几何
        translate=0.1,
        scale=0.5,
        fliplr=0.5,            # 水平翻转安全（书脊左右互换不影响"是不是书"）
        flipud=0.0,            # 垂直翻转会把书变成倒立，现实中不存在
        hsv_h=0.015,
        hsv_s=0.5,
        hsv_v=0.4,
        mosaic=1.0,
        amp=True,
        plots=True,
        verbose=True,
    )
    t0 = time.time()
    results = model.train(**cfg)
    print(f"[train] 结束，用时 {(time.time()-t0)/60:.1f} min")

    # 把关键指标落一个 json，方便对比不同实验
    try:
        metrics = getattr(results, "results_dict", None) or {}
        best = ROOT / "runs" / args.name / "weights" / "best.pt"
        summary = {
            "model": args.model,
            "imgsz": args.imgsz,
            "batch": args.batch,
            "epochs": args.epochs,
            "data": str(data),
            "best_pt": str(best) if best.exists() else None,
            "metrics": {k: float(v) for k, v in metrics.items()},
        }
        (ROOT / "runs" / args.name / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("[train] summary:", json.dumps(summary["metrics"], ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(f"[train] 写 summary 失败（不影响权重）：{e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
