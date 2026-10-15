# -*- coding: utf-8 -*-
"""单调性纠错：书在架上按索书号递增，逆序点几乎必然是「读错了一位」。

【依据】report.py 实测：每格 0~7 处违例，抓到的位置与人工核对读错的位置吻合。
【做法】对每个逆序点，尝试**单字符形近替换**（3↔8、6↔8、R↔B 这类），
看替换后能否让局部恢复单调（前驱 ≤ 本条 ≤ 后继）。
【红线】只有**唯一**一个替换方案能恢复单调时才动手；有多个方案时只标记不动。
理由：乱纠一个错的代价是「误报错架」，馆员白跑一趟，比读不出更糟。
"""
import re

NUM = re.compile(r"^([A-Z]+)(\d+)(?:\.(\d+))?(?:-(\d+))?$")
CUT = re.compile(r"^([A-Z])(\d+)(?:-(\d+))?$")

# OCR 实测形近混淆（双向使用）。只收实测出现过的，不脑补。
_CONFUSIONS = [
    ("3", "8"), ("3", "9"), ("6", "8"), ("6", "5"), ("5", "8"), ("5", "3"),
    ("0", "8"), ("0", "6"), ("1", "7"), ("1", "4"), ("2", "7"), ("9", "8"),
    ("4", "1"), ("7", "1"), ("8", "0"), ("8", "3"), ("8", "6"),
    ("B", "R"), ("R", "B"), ("Z", "2"), ("2", "Z"), ("L", "1"), ("1", "L"),
    ("O", "0"), ("0", "O"), ("S", "5"), ("5", "S"), ("G", "6"), ("6", "G"),
]
CONF = {}
for a, b in _CONFUSIONS:
    CONF.setdefault(a, set()).add(b)
    CONF.setdefault(b, set()).add(a)


def sort_key(call_no: str):
    """完整索书号排序键（分类号 + 种次号），复本相等是允许的。"""
    if not call_no:
        return ("~", 0, 0, "", "", 0)
    cls, _, cutter = (call_no or "").partition("/")
    m = NUM.match(cls)
    if not m:
        return ("~", 0, 0, "", "", 0)
    letter, i, d, aux = m.groups()
    mc = CUT.match(cutter) if cutter else None
    if mc:
        cl, cn, caux = mc.groups()
        return (letter, int(i), int(d or 0), aux or "", cl, int(cn))
    return (letter, int(i), int(d or 0), aux or "", "", 0)


def _variants(tok: str):
    """tok 的所有单字符形近变体（含原样，已去重）。"""
    out = {tok}
    for idx, ch in enumerate(tok):
        for alt in CONF.get(ch, ()):
            out.add(tok[:idx] + alt + tok[idx + 1:])
    return out


def _call_no_variants(r):
    """一条记录 call_no 的形近变体集合。分类号和种次号各自单独换一个字符；
    若记录带 cls_alts（如 JO-43 -> [J0-43, J8-43]），候选一并进池。"""
    cls, sep, cutter = r["call_no"].partition("/")
    outs = set()
    for c in _variants(cls):
        outs.add(c if not sep else f"{c}/{cutter}")
    if sep and cutter:
        for u in _variants(cutter):
            outs.add(f"{cls}/{u}")
    for alt in (r.get("cls_alts") or []):
        outs.add(f"{alt}/{cutter}" if sep else alt)
    outs.discard(r["call_no"])
    return outs


def apply(records):
    """就地纠错。返回 (修正数, 存疑标记数)。

    只用记录自身的 call_no 与邻居关系，不看真值 —— 这保证它在任何格子上都能用。
    """
    recs = [r for r in records if r.get("call_no")]
    recs.sort(key=lambda r: r["x"])
    keys = [sort_key(r["call_no"]) for r in recs]

    fixed, ambiguous = 0, 0
    n = len(recs)
    for i in range(1, n):
        if keys[i] >= keys[i - 1]:
            continue
        # 逆序点：尝试修 recs[i]（或前一条 recs[i-1]），恢复局部单调
        cands = []
        for tgt in (i, i - 1):
            for v in _call_no_variants(recs[tgt]):
                kv = sort_key(v)
                if v == recs[tgt]["call_no"]:
                    continue
                if tgt == i:
                    # 修本条：前驱 <= 修后 <= 后继
                    ok = kv >= keys[i - 1] and (i + 1 >= n or kv <= keys[i + 1])
                else:
                    # 修前一条：再前一条 <= 修后 <= 本条
                    ok = kv <= keys[i] and (i - 2 < 0 or kv >= keys[i - 2])
                if ok:
                    cands.append((tgt, v))
        # 去重后若唯一才动手
        uniq = set(cands)
        if len(uniq) == 1:
            tgt, v = cands[0]
            old = recs[tgt]["call_no"]
            recs[tgt]["call_no"] = v
            cls, _, cutter = v.partition("/")
            recs[tgt]["cls"] = cls
            if cutter:
                recs[tgt]["cutter"] = cutter
                recs[tgt]["complete"] = True
            recs[tgt]["flags"].append("MONO_FIXED")
            keys[tgt] = sort_key(v)
            fixed += 1
            print(f"    单调性修正 x≈{recs[tgt]['x']:.0f}: {old} -> {v}")
        elif len(uniq) > 1:
            recs[i]["flags"].append("MONO_AMBIG")
            ambiguous += 1
    return fixed, ambiguous


def dup_align(records):
    """复本交叉对齐：相邻两条**同种次号**的记录，类号只差一个形近字符、
    且当前破坏单调 —— 把唯一能恢复局部单调的那种对齐方案落实。

    实测：J852/X506(x=59) 与 J652/X506(x=180) 是同书复本（种次号完全一致），
    8↔6 形近；把前者对齐到 J652 后全段单调恢复，且是唯一可行方案。
    红线不变：两种对齐都可行（=分不清谁错）时一个都不动。
    """
    recs = [r for r in records if r.get("call_no") and "/" in r["call_no"]]
    recs.sort(key=lambda r: r["x"])
    n = len(recs)
    fixed = 0
    for i in range(n - 1):
        a, b = recs[i], recs[i + 1]
        if abs(a["x"] - b["x"]) > 150:
            continue
        ca, _, ua = a["call_no"].partition("/")
        cb, _, ub = b["call_no"].partition("/")
        if not ua or ua != ub:
            continue
        if len(ca) != len(cb):
            continue
        diffs = [k for k, (x, y) in enumerate(zip(ca, cb)) if x != y]
        if len(diffs) != 1:
            continue
        d0 = diffs[0]
        if cb[d0] not in CONF.get(ca[d0], ()):
            continue                      # 不是形近混淆，不碰
        ka, kb = sort_key(a["call_no"]), sort_key(b["call_no"])
        if ka <= kb:
            continue                      # 本来就单调
        pre = sort_key(recs[i - 1]["call_no"]) if i >= 1 else None
        nxt = sort_key(recs[i + 2]["call_no"]) if i + 2 < n else None
        va, vb = f"{cb}/{ua}", f"{ca}/{ub}"
        kva, kvb = sort_key(va), sort_key(vb)
        ok_a = (pre is None or kva >= pre) and kva <= kb
        ok_b = kvb >= ka and (nxt is None or kvb <= nxt)
        fixes = []
        if ok_a:
            fixes.append((a, va))
        if ok_b:
            fixes.append((b, vb))
        if len(fixes) == 1:
            r, v = fixes[0]
            old = r["call_no"]
            r["call_no"] = v
            r["cls"] = v.split("/")[0]
            r["flags"].append("DUP_ALIGNED")
            fixed += 1
            print(f"    复本对齐 x≈{r['x']:.0f}: {old} -> {v}")
    return fixed


def dup_cutter_fix(records, unmatched):
    """未配对种次号反推：某条记录的种次号首字母是被猜的（cutter_alts 非空），
    而未配对的那个读数恰好等于「另一个候选 + 相同余部」-> 采信它。

    实测：0705-3 被猜成 O705-3（候选 O/D/Q），同格另一本复本读出 D705-3
    却因类号缺失而落单 —— D 在候选里，故改判 D705-3。
    """
    fixed = 0
    for r in records:
        alts = r.get("cutter_alts") or []
        if not alts or not r.get("cutter"):
            continue
        for u in unmatched or []:
            t = (u.get("text") or "").strip()
            if (t and t != r["cutter"] and len(t) == len(r["cutter"])
                    and t[1:] == r["cutter"][1:] and t[0] in alts):
                old = r["cutter"]
                r["cutter"] = t
                r["call_no"] = f'{r["cls"]}/{t}'
                r["flags"].append("DUP_CUTTER_ALIGNED")
                fixed += 1
                print(f"    复本种次号对齐 x≈{r['x']:.0f}: "
                      f'{r["cls"]}/{old} -> {t}')
                break
    return fixed
