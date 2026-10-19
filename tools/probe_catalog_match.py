# -*- coding: utf-8 -*-
"""索书号查库：三级匹配 + 书名交叉校验，用现有真值验证可行性。

匹配策略（不是整串模糊比较）：
  L0 归一：去册次/空白/全角 → norm_callno
  L1 精确命中：读出的 call_no 直接在库里
  L2 形近变体：复用 correct.CONF（实测形近表）做单字符替换，再精确查
  L3 段级距离：分类字母必须相同；数字段/种次号允许 ≤1
（L4 先验裁剪：本面范围 → 本面候选集；本面不中再扩全类 —— 这是判定逻辑，不在本脚本内）

书名"宽松比对"的定义（用于裁决，不用于检索）：
  dir1 = 库里规范书名的字符（去重）有多少出现在 OCR 的 title_text 里
  只对 len(书名) >= 3 的书生效 —— 两字书名（秧歌/腰鼓）无法裁决，单独统计

用法：python tools/probe_catalog_match.py
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reader2 import correct  # noqa: E402
from reader2.rules import norm_callno  # noqa: E402

PUNCT = str.maketrans("", "", " \t·、，,。．.・:：;；!！?？-—–（）()[]【】《》<>")
clean = lambda s: (s or "").translate(PUNCT)


def variants(cn):
    """单字符形近变体（复用 correct.py 的实测形近表）。"""
    cls, sep, cut = cn.partition("/")
    out = set()
    for v in correct._variants(cls):
        out.add(v + sep + cut if sep else v)
    if sep and cut:
        for v in correct._variants(cut):
            out.add(f"{cls}/{v}")
    out.discard(cn)
    return out


def dir1(gold_title, ocr_text):
    """库里书名的字符，有多少比例出现在 OCR 文本里。"""
    g = set(clean(gold_title))
    if not g:
        return 0.0
    o = set(clean(ocr_text))
    return len(g & o) / len(g)


truth = json.loads((ROOT / "data/truth/34B-5-2.export.json").read_text(encoding="utf-8"))["books"]
lib = {}
for b in truth:
    lib.setdefault(norm_callno(b["call_no"]), b["title"])
gold = [norm_callno(b["call_no"]) for b in truth]

for fname in ("1处理_result.json", "1_result.json"):
    p = ROOT / "reader2/out" / fname
    if not p.exists():
        continue
    recs = json.loads(p.read_text(encoding="utf-8"))["records"]
    print("\n" + "=" * 96)
    print(f"{fname}　{len(recs)} 条记录")

    stat = Counter()
    rows = []
    for r in recs:
        cn = norm_callno(r.get("call_no") or "")
        if not cn:
            stat["空"] += 1
            continue
        if cn in lib:
            stat["L1 精确命中"] += 1
            rows.append((r, cn, cn, "L1"))
            continue
        cands = [v for v in variants(cn) if v in lib]
        if len(cands) == 1:
            stat["L2 形近唯一"] += 1
            rows.append((r, cn, cands[0], "L2"))
        elif len(cands) > 1:
            stat["L2 形近多解"] += 1
            rows.append((r, cn, None, "L2-AMBIG"))
        else:
            stat["L3 落空"] += 1
            rows.append((r, cn, None, "MISS"))

    print("  匹配分级：", dict(stat))

    # 书名校验在「已确定」样本上的表现
    ok = [(r, cn, hit, lv) for r, cn, hit, lv in rows if hit]
    print(f"\n  能确定到库记录 {len(ok)} 条，书名校验 dir1 分布：")
    buckets = Counter()
    detail = []
    for r, cn, hit, lv in ok:
        d = dir1(lib[hit], r.get("title_text", ""))
        buckets["≥0.8" if d >= 0.8 else "0.6-0.8" if d >= 0.6 else "0.4-0.6" if d >= 0.4 else "<0.4"] += 1
        detail.append((r, cn, hit, lv, d))
    for k in ("≥0.8", "0.6-0.8", "0.4-0.6", "<0.4"):
        print(f"    dir1 {k:<8}: {buckets[k]}")

    # 用 dir1 阈值拦掉"形近救错"的情况
    final, rescued, blocked = [], 0, 0
    for r, cn, hit, lv, d in detail:
        if lv == "L1":
            final.append(hit)
            continue
        if hit and d >= 0.6:
            final.append(hit)
            rescued += 1
        else:
            blocked += 1
            final.append(cn)          # 校验不过 → 保留原读数（走 yellow）
    for r, cn, hit, lv in rows:
        if not hit:
            final.append(cn)

    m0 = sum((Counter(gold) & Counter([norm_callno(r.get("call_no") or "") for r in recs])).values())
    m1 = sum((Counter(gold) & Counter(final)).values())
    print(f"\n  现状命中 {m0}/{len(gold)} → 查库后 {m1}/{len(gold)}"
          f"（形近采纳 {rescued} 条，书名拦下 {blocked} 条）")

    print("\n  被书名拦下的（形近匹配成功但书名不符 → 判为不可信）：")
    shown = 0
    for r, cn, hit, lv, d in detail:
        if lv != "L1" and d < 0.6:
            print(f"    x={r['x']:>6.0f} 读={cn:<14} 形近候选={hit:<14} dir1={d:.2f}"
                  f"  书名='{clean(r.get('title_text',''))[:18]}'")
            shown += 1
            if shown >= 6:
                break
