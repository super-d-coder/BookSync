# -*- coding: utf-8 -*-
"""书名检索可行性 v2：修正 call_no 归一（去册次），并检验"书名挂载是否整体错位"。

v1 发现一个可疑现象：强命中的 7 条里，连续三条（x=2453/2550/2640）各自匹配到的
call_no 恰好是**前一条**应该对应的书。像是整体位移了一格。这里专门验它。

用法：python tools/probe_title_match.py
"""
import json
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reader2.rules import norm_callno  # noqa: E402

PUNCT = str.maketrans("", "", " \t·、，,。．.・:：;；!！?？-—–（）()[]【】《》<>")


def clean(s):
    return (s or "").translate(PUNCT)


def lcs(a, b):
    if not a or not b:
        return 0
    return SequenceMatcher(None, a, b).find_longest_match(0, len(a), 0, len(b)).size


def cover(query, cand):
    q, c = clean(query), clean(cand)
    return lcs(q, c) / len(c) if (q and c) else 0.0


truth = json.loads((ROOT / "data/truth/34B-5-2.export.json").read_text(encoding="utf-8"))["books"]
lib = [(clean(b["title"]), norm_callno(b["call_no"]), b["title"], b.get("seq")) for b in truth]
gold = [x[1] for x in lib]

print(f"库 {len(lib)} 本 / 归一后唯一 call_no {len(set(gold))} 个（册次后缀已去）")
print("\n真值序列（seq → call_no → 书名）：")
for b in truth:
    print(f"  {b.get('seq'):>2}  {norm_callno(b['call_no']):<14} {b['title']}")

for fname in ("1_result.json", "1处理_result.json"):
    p = ROOT / "reader2/out" / fname
    if not p.exists():
        continue
    recs = json.loads(p.read_text(encoding="utf-8"))["records"]
    print("\n" + "=" * 96)
    print(f"{fname}　记录 {len(recs)} 条")

    base = [norm_callno(r.get("call_no", "")) for r in recs if r.get("call_no")]
    m_base = sum((Counter(gold) & Counter(base)).values())

    rows = []
    for r in recs:
        tt = r.get("title_text", "")
        ranked = sorted(((cover(tt, t), c, t) for t, c, _, _ in lib), reverse=True)
        s1, c1, t1 = ranked[0]
        s2 = ranked[1][0]
        rows.append(dict(r=r, tt=tt, s1=s1, c1=c1, t1=t1, gap=s1 - s2))

    texts = [clean(x["tt"]) for x in rows]
    hit_strict = sum(1 for _, _, raw, _ in lib if clean(raw) and any(clean(raw) in x for x in texts))
    print(f"  Q1 书名覆盖率（严格子串）：{hit_strict}/{len(lib)}")

    strong = [x for x in rows if x["s1"] >= 0.6 and x["gap"] >= 0.15]
    print(f"  Q2 强命中 {len(strong)} / 弱命中 {sum(1 for x in rows if x['s1'] >= 0.6 and x['gap'] < 0.15)}"
          f" / 无命中 {sum(1 for x in rows if x['s1'] < 0.6)}")

    new = []
    for x in rows:
        orig = norm_callno(x["r"].get("call_no") or "")
        new.append(x["c1"] if (x["s1"] >= 0.6 and x["gap"] >= 0.15) else orig)
    m_new = sum((Counter(gold) & Counter(new)).values())
    print(f"  Q3 现状 {m_base}/{len(gold)} → 书名覆盖后 {m_new}/{len(gold)}")

    # 序列错位检验：把强命中按 x 排序，看它们的 c1 是否构成真值序列的连续段
    seq_strong = [x["c1"] for x in sorted(strong, key=lambda z: z["r"]["x"])]
    print(f"\n  强命中 call_no 序列（按 x）：{seq_strong}")
    best_off, best_hit = None, -1
    for off in range(-3, 4):
        hits = 0
        for i, c in enumerate(seq_strong):
            j = i + off
            if 0 <= j < len(gold) and c == gold[j]:
                hits += 1
        if hits > best_hit:
            best_off, best_hit = off, hits
    print(f"  与真值序列做位移比对：最佳位移 {best_off:+d} 命中 {best_hit}/{len(seq_strong)}")
    print(f"    （0 = 完全对齐；非 0 说明书名/记录按 x 对齐时整体错了几本）")
