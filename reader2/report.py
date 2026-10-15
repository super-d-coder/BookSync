# -*- coding: utf-8 -*-
"""不依赖真值的评估 —— 换到一个新格子时，这是唯一能立刻用的手段。

【为什么需要它】
真值只有一个格（34B-5-2）。其余格子的识别结果，没法算「准确率」。
但有三条**免费且强力**的自洽约束，不需要馆方库、不需要人工标注：

  ① 格式：读出来的东西是不是「分类号/种次号」的样子
  ② **单调性**：书在架上按索书号递增排列，所以同一格自左向右应**单调不减**。
     出现逆序 → 该处几乎必然读错了。（实测：`J1.421` 夹在 J732.x 之后被一句抓出）
     这是本文件里价值最高的一条 —— 它把「读错一位」从「无法发现」变成「可发现」。
  ③ 复本：相邻两条完全相同 = 复本，属正常现象，不算错。

【跨图对比】同一格拍两张（原图 vs 前端处理图），两遍读数是否一致 ——
一致 = 高置信；不一致 = 至少一边错。这是目前最有价值的「无真值」信号，
也直接量化了「多拍一张值不值」。

用法：
    python reader2/report.py data/book/*.jpg
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from reader2 import config as C  # noqa: E402
from reader2 import locate, rules, scan  # noqa: E402
from reader2.build import build_records  # noqa: E402

NUM = re.compile(r"^([A-Z]+)(\d+)(?:\.(\d+))?(?:-(\d+))?$")


def sort_key(call_no: str):
    """把分类号变成可排序的键：J8 < J8-43 < J80 < J722.4 < J732.5。"""
    cls = (call_no or "").split("/")[0]
    m = NUM.match(cls)
    if not m:
        return ("~", 0, 0, "")
    letter, i, d, aux = m.groups()
    return (letter, int(i), int(d or 0), aux or "")


def check_monotonic(records):
    """返回破坏「自左向右递增」的位置（复本并列是允许的）。"""
    bad, prev, prev_rec = [], None, None
    for r in sorted(records, key=lambda x: x["x"]):
        if not r.get("cls"):
            continue
        k = sort_key(r["call_no"])
        if prev is not None and k < prev:
            bad.append({"prev": prev_rec["call_no"], "here": r["call_no"],
                        "x": round(r["x"])})
        prev, prev_rec = k, r
    return bad


def load_hits(stem, band_name, y0, y1):
    cp = C.OUT_DIR / f"{stem}_{band_name}_{y0}-{y1}_scan.json"
    if not cp.exists():
        return None
    return [scan.Hit(**h) for h in json.loads(cp.read_text(encoding="utf-8"))]


def run_one(path: Path):
    """优先直接读 run_all 的结果文件（含三路投票与纠错的最终记录）；
    没有结果文件时退回「从缓存重新装配」的老路。"""
    stem = path.stem
    f = C.OUT_DIR / f"{stem}_result.json"
    if f.exists():
        data = json.loads(f.read_text(encoding="utf-8"))
        return None, data.get("cell_codes") or [], data["records"], None
    img = scan.load_image(path)
    if img is None:
        return None
    loc = locate.locate_bands(img)
    if loc is None:
        return None
    lab = load_hits(stem, "label", *loc.label)
    spn = load_hits(stem, "spine", *loc.spine)
    if lab is None or spn is None:
        return None
    built = build_records(lab, spn)
    return loc, scan.read_cell_codes(img), built["records"], built


def cell_of(codes):
    """从这一格拍到的条码里选出「属于本格」的那个。

    规律（实测）：格位码贴在格子**下方**的层板上，所以定位给出的下层板
    附近那个码就是本格。这里退一步，只要解出码就用它的最后一段做格号。
    """
    return codes[-1] if codes else "?"


def main():
    paths = [Path(p) for p in sys.argv[1:]]
    results = {}
    print("=" * 78)
    for p in paths:
        r = run_one(p)
        if r is None:
            print(f"{p.name:14s} 跳过（无定位或无缓存）")
            continue
        loc, codes, recs, built = r
        results[p.stem] = (loc, codes, recs)
        bad = check_monotonic(recs)
        comp = sum(1 for x in recs if x.get("complete"))
        print(f"{p.name:14s} 格={cell_of(codes):9s} 读出 {len(recs):2d} 条"
              f"（完整 {comp}）· 单调性违例 {len(bad)} 处")
        for b in bad:
            print(f"                 ⚠ {b['prev']} → {b['here']}  (x≈{b['x']})")

    # 同格双图对比：原图 vs 处理图
    print("\n" + "=" * 78)
    print("同格双图对比（原图 vs 前端处理图）")
    pairs = []
    for stem in results:
        if stem.endswith("处理"):
            base = stem[:-2]
            if base in results:
                pairs.append((base, stem))
    for a, b in sorted(pairs):
        ca = Counter(r["call_no"] for r in results[a][2] if r.get("call_no"))
        cb = Counter(r["call_no"] for r in results[b][2] if r.get("call_no"))
        both = ca & cb
        only_a = sorted((ca - cb).elements())
        only_b = sorted((cb - ca).elements())
        union = sum((ca | cb).values())
        print(f"\n  格 {cell_of(results[a][1])}   {a}.jpg ↔ {b}.jpg")
        print(f"    两图一致 {sum(both.values())} 条 · 并集 {union} 条 · "
              f"一致率 {sum(both.values())/union:.1%}" if union else "")
        if only_a:
            print(f"    只有原图读到：{only_a}")
        if only_b:
            print(f"    只有处理图读到：{only_b}")
    print("\n（注：'一致'只代表两遍读数相同，不代表正确；它衡量的是「多拍一张能带来多少额外交集」）")


if __name__ == "__main__":
    main()
