# -*- coding: utf-8 -*-
"""并行预扫描：把多张图的扫描结果写进缓存，之后 run_all 走缓存只要约 1 秒。

单张串行约 200 秒（8 次 OCR 推理），跑一批图太慢。
这里把「一条带的某一段」当作一个任务丢进多进程池，**每个 worker 自己加载一次模型**，
之后复用 —— 段与段之间本来就没有依赖。

用法（项目根目录）：
    python reader2/prefetch.py data/book/*.jpg --jobs 4
    python reader2/prefetch.py data/book/2.jpg --fresh
"""
import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _scan_task(task):
    """worker：扫一段。参数必须可 pickle，所以只传路径与数值，图在子进程里自己读。

    ⚠ 试过但**回滚**的两件事（留在这里避免后人重踩）：
      · `paddle.set_num_threads(1)` —— paddle 3.x 没有这个方法，会 AttributeError；
      · `paddle.set_flags({"FLAGS_paddle_num_threads": 1})` 以及同名环境变量 ——
        会让子进程直接 `OSError: [WinError 127] 找不到指定的程序`（DLL 加载失败）。
      · `OMP_NUM_THREADS=1` 之类可以设，但实测对 Paddle 的线程池无效。

    所以「8 进程只有 2.3 倍收益」这个问题**还没解决**，
    真正的瓶颈已用逐阶段打点确认是 OCR 推理本身（占 84% 时间），
    后续要靠「给 PaddleOCR 传线程参数」或「上 GPU」来解，而不是在这里设环境变量。

    另外：朝向判断已提到主进程（`rotate` 标志），子进程不再重算全图行投影。
    """
    img_path, rotate, y0, y1, x0, x1, zoom, seg_idx, variant = task
    import cv2
    from reader2 import scan
    img = scan.load_image(img_path, orient=False)
    if img is None:
        return []
    if rotate:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    hits = scan.scan_segment(img, y0, y1, x0, x1, zoom, seg_idx, variant=variant)
    return [(h.x, h.y, h.text, h.score, h.seg, h.h, h.variant) for h in hits]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--model", default=None, choices=["medium", "mobile"],
                    help="OCR 模型：mobile 比 medium 快约 4 倍（实测单段 20.5s->4.9s）")
    ap.add_argument("--nseg", type=int, default=None,
                    help="水平分段数（默认取 config.NSEG=4）。段数越少越快，但旋转后"
                         "长边超过 DET_LIMIT(2000) 就会被 OCR 内部缩放、字高下降。")
    args = ap.parse_args()

    from reader2 import config as C, locate, scan
    if args.model:
        C.OCR_MODEL = args.model
    if args.nseg:
        C.NSEG = args.nseg
    print(f"OCR 模型：{C.OCR_MODEL}   分段数：{C.NSEG}")

    C.OUT_DIR.mkdir(parents=True, exist_ok=True)

    plan = []      # [(img_path, stem, band_name, y0, y1, zoom)]
    rotates = {}   # img_path -> 是否顺时针转 90°
    for p in args.images:
        path = Path(p)
        img = scan.load_image(path)          # 主进程做一次朝向判断（贵），子进程不再做
        if img is None:
            print(f"跳过（读不到）：{path}")
            continue
        raw = scan.load_image(path, orient=False)
        rotates[str(path)] = 1 if (img.shape[1] != raw.shape[1]) else 0
        loc = locate.locate_bands(img)
        if loc is None:
            print(f"跳过（定位失败）：{path}")
            continue
        print(f"{path.name:14s} {img.shape[1]}x{img.shape[0]}  "
              f"label={tuple(loc.label)}  spine={tuple(loc.spine)}  ({loc.source})")
        for name, band, zoom in (("label", loc.label, C.LABEL_ZOOM),
                                 ("spine", loc.spine, C.SPINE_ZOOM)):
            plan.append((str(path), path.stem, name, band[0], band[1], zoom))

    tasks, owners = [], []
    # F9 修复：缓存名必须与 run_all.scan_cached 的读取名**完全一致**
    # （{stem}_{带}_{y0}-{y1}_seg{N}_{model}_{variant}_scan.json，且每路变体各一份），
    # 否则预扫全部白跑。路数同 C.VOTES（orig + clahe）。
    for img_path, stem, name, y0, y1, zoom in plan:
        for variant in C.VOTES:
            cp = C.OUT_DIR / f"{stem}_{name}_{y0}-{y1}_seg{C.NSEG}_{C.OCR_MODEL}_{variant}_scan.json"
            if cp.exists() and not args.fresh:
                print(f"  跳过（已有缓存）：{cp.name}")
                continue
            raw = scan.load_image(img_path, orient=False)
            W = (raw.shape[0] if rotates[img_path] else raw.shape[1])
            for i, (x0, x1) in enumerate(scan.segment_bounds(W)):
                tasks.append((img_path, rotates[img_path], y0, y1, x0, x1, zoom, i, variant))
                owners.append((stem, name, y0, y1, variant))

    if not tasks:
        print("\n没有需要跑的任务。")
        return

    print(f"\n共 {len(tasks)} 个任务，{args.jobs} 个进程并行……")
    buckets = {}
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        for i, out in enumerate(ex.map(_scan_task, tasks)):
            buckets.setdefault(owners[i], []).extend(out)

    for (stem, name, y0, y1, variant), hits in buckets.items():
        cp = C.OUT_DIR / f"{stem}_{name}_{y0}-{y1}_seg{C.NSEG}_{C.OCR_MODEL}_{variant}_scan.json"
        hits.sort(key=lambda h: h[0])
        cp.write_text(json.dumps(
            [{"x": h[0], "y": h[1], "text": h[2], "score": h[3], "seg": h[4],
              "h": h[5], "variant": h[6]}
             for h in hits], ensure_ascii=False), encoding="utf-8")
        print(f"  写入 {cp.name}（{len(hits)} 块）")


if __name__ == "__main__":
    main()
