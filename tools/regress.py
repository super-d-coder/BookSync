# -*- coding: utf-8 -*-
"""识别回归：把**所有有真值的图**跑一遍，一格一行报「本数 / 有号 / 对」。

用法（项目根）：

    python tools/regress.py              # 跑一遍，和上次存的基线比
    python tools/regress.py --save       # 跑一遍，并把结果存成新基线
    python tools/regress.py --only 25A-1-2

真值在 `data/truth/<格号>.json`，至少要有 `image` / `books[].call_no`。
`main_class` 不给就按格号第一位猜（25/26/2x → I，34 → J）。

**它不是"准确率"的终审**：真值里 25A-1-2 那份来自主人逐本复核、
34B-5-2 / 25A-2-2 来自更早的人工核对；三格样本量小，能挡住"明显变差"，
挡不住"好一点点"。它的主要用途是**改完前后对比**，而不是给对外报数。
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

TRUTH_DIR = ROOT / "data" / "truth"
BASE = TRUTH_DIR / "_baseline.json"
METRIC = "books_with_cls"   # 本数口径：只数有分类号的（碎片不算），和界面一致


def guess_class(cell_id: str) -> str:
    """25A-1-2 → I；34B-5-2 → J。**只在真值文件没写 main_class 时用**。"""
    return "J" if str(cell_id).strip().upper().startswith("34") else "I"


def cases(only=None):
    out = []
    for p in sorted(TRUTH_DIR.glob("*.json")):
        if p.name.startswith("_"):
            continue
        # 同一格常常有两个文件（`X.json` 与 `X.export.json`）—— 只取不带 export 的那个
        if p.name.endswith(".export.json"):
            continue
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception as e:                       # noqa: BLE001
            print(f"  跳过 {p.name}：{e}")
            continue
        if not d.get("books") or not d.get("image"):
            continue
        if only and d.get("cell_id") != only:
            continue
        out.append(d)
    return out


def key(call_no, volume=None):
    """比对用的键：真值把卷次写进号里（`I247.57/Z882 (2)`），
    引擎把它单独放在 volume —— 不拼起来就会把"读对了"判成"缺"。"""
    k = (call_no or "").strip().upper()
    v = (volume or "").strip()
    return f"{k} {v}".strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true", help="把这次结果存成基线")
    ap.add_argument("--only", default=None, help="只跑某一格，如 25A-1-2")
    args = ap.parse_args()

    items = cases(args.only)
    if not items:
        print("data/truth 里没有可用的真值（需要 image + books[].call_no）")
        return 1

    import booksync.core.infrastructure.recognizer.spine as S

    rec = S.SpineRecognizer(Path(os.environ.get("TEMP", ".")) / "bs_regress",
                            ROOT / "weights" / "spine_seg.onnx")
    base = json.load(open(BASE, encoding="utf-8")) if BASE.exists() else {}
    # 口径变了就不许比：旧基线数的是"引擎切出几个"（含碎片），现在数"有分类号的"。
    # 直接相减会得出"本数 -3"这种看着像退化、其实是换了尺子的结论。
    if base and base.get("_metric") != METRIC:
        print(f"⚠ 基线口径是 {base.get('_metric') or '旧版（含碎片）'}，当前是 {METRIC} —— "
              f"不可比，本次只报数、不报变化。重存一次基线即可（--save）。")
        base = {}

    now = {}
    rows = []

    for d in items:
        cell_id = d.get("cell_id") or Path(d["image"]).stem
        img = ROOT / d["image"]
        if not img.exists():
            print(f"  {cell_id:10s} 图不存在：{d['image']}")
            continue
        want = Counter(key(b["call_no"]) for b in d["books"] if b.get("call_no"))
        t0 = time.time()
        cell = rec.recognize(img.read_bytes(),
                             main_class=d.get("main_class") or guess_class(cell_id))
        dt = time.time() - t0
        # **本数口径必须和界面一致**：`cls` 为空的是碎片（书脊上的杂字），
        # 复核页把它过滤掉、头部"N 本"也不数它。工具若数全部读数，
        # 那些缝/杂字会让本数虚高，看着像"系统多了一本"，其实是统计错了。
        books = [b for b in cell.books if b.cls]
        n_orphan = len(cell.books) - len(books)
        got = Counter(key(b.call_no, getattr(b, "volume", None))
                      for b in books if b.call_no)
        hit = sum((got & want).values())
        now[cell_id] = {
            "books": len(books),
            "orphans": n_orphan,
            "with_no": sum(got.values()),
            "hit": hit,
            "total": sum(want.values()),
            "sec": round(dt, 1),
        }
        rows.append((cell_id, now[cell_id], want, got))

    print(f"\n{'格号':12s} {'本数':>4s} {'碎片':>4s} {'有号':>4s} {'对/真值':>9s} {'正确率':>7s} {'耗时':>6s}   变化")
    print("-" * 78)
    for cell_id, r, want, got in rows:
        rate = 100.0 * r["hit"] / max(1, r["total"])
        prev = base.get(cell_id)
        delta = ""
        if prev:
            d_books = r["books"] - prev.get("books", 0)
            d_no = r["with_no"] - prev.get("with_no", 0)
            d_hit = r["hit"] - prev.get("hit", 0)
            if d_books or d_no or d_hit:
                delta = f"本{d_books:+d} 号{d_no:+d} 对{d_hit:+d}"
            else:
                delta = "没变"
        print(f"{cell_id:12s} {r['books']:4d} {r.get('orphans', 0):4d} {r['with_no']:4d} "
              f"{r['hit']:4d}/{r['total']:<4d} {rate:6.0f}% {r['sec']:5.1f}s   {delta}")

    # 没对上的逐条摊开 —— 只有一排数字，人没法判断改得对不对
    for cell_id, r, want, got in rows:
        if r["hit"] == r["total"] and r["with_no"] == r["total"]:
            continue
        miss = list((want - got).elements())
        extra = list((got - want).elements())
        print(f"\n[{cell_id}] 缺 {len(miss)} 条" + (f"：{miss[:6]}" if miss else ""))
        print(f"[{cell_id}] 多 {len(extra)} 条" + (f"：{extra[:6]}" if extra else ""))

    if args.save:
        now["_saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        now["_metric"] = METRIC
        json.dump(now, open(BASE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"\n已存基线：{BASE.relative_to(ROOT)}")
    else:
        print("\n（没存基线；确认这次结果可以当基准就跑 `--save`）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
