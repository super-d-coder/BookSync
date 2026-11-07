# -*- coding: utf-8 -*-
"""装配：把书标带读到的文本块，组装成「索书号 + 位置」列表。

【为什么不逐本切分】
密集区的书很薄（60~80 px），而标签上的索书号是「两列竖排」：
同一本书的两列在 x 上相距 30~50 px，与相邻书的间距（60~80 px）是同一量级。
所以靠文本块 x 位置做 1D 聚类，必然把邻书吞进来 —— 实测把 32 本并成了 19 条。
几何切分（书脊暗缝）同样不可靠：书标带内实测只找到 30 条缝，
且在 x=1909~2771 的密集段一条都没有。

【换一个角度就成立了】
分类号列与种次号列**各自**按 x 排序后，顺序都等于书的顺序。
所以正确做法不是「切分」，而是「两列分别排序后对齐配对」：
  · 用全局最优的单调对齐（动态规划，允许两侧跳过），而不是逐对找最近邻；
  · 配不上的 token 不是「丢弃」，而是显式记帐 ——
    只读到分类号的书照样输出（标 CLS_ONLY），因为它本身就是有价值的信息。
"""
from typing import Dict, List

from . import config as C
from . import rules, title
from .scan import Hit, dedup

SKIP_COST = 50.0   # 让某个 token 落单的代价；需与「平均配对距离」同量级
MAX_PAIR_D = 120   # 超过此 x 距离的两块不允许配对


def classify_hits(hits, main_class: str = rules.MAIN_CLASS_DEFAULT):
    """把文本块分成「分类号 / 种次号 / 其它」，并对首字符做有依据的修复。

    返回的 token 元组统一为 (hit, text, flags, alts)：
      alts = 其它候选读法（如 JO-43 -> [J0-43, J8-43]），交给 correct.py
      用单调性约束做最终裁决；没有歧义时为空。
    """
    cls_toks, cut_toks, others = [], [], []
    for h in dedup(hits):
        t = rules.normalize(h.text)
        if not t:
            continue
        if t.startswith(main_class) and rules.looks_like_class(t):
            cls_toks.append((h, t, [], []))
        elif rules.looks_like_cutter(t) and not t.startswith(main_class):
            cut_toks.append((h, t, [], []))
        elif t[0].isdigit() and ("." in t or "-" in t) \
                and main_class in rules.DIGIT_AS_LETTER.get(t[0], "") \
                and not rules.NUMERIC_DOT_RE.match(t) \
                and rules.CLASS_RE.match(main_class + t[1:]):
            # 首字母被读成**形近数字**（实测 25A 面：I247.57 整批读成 1247.57 —— I↔1）。
            # 三重保险，缺一不换：
            #   ① 主类字母与首数字必须在形近表里（I↔1、O↔0；J 与 7 不是形近，
            #      705-3 绝不许变成 J05-3 —— 基线上这条是真类号 J8-43 的组成部分）
            #   ② 前补主类字母不成立（1247.57 → J1247.57 点前四位，非法）——
            #      652.1 两种都像 → 不进这支，落回下面的前补（旧行为，零回归）
            #   ③ 替换后整体像分类号
            cls_toks.append((h, main_class + t[1:], ["CLS_LEAD_DIGIT_FIXED"], []))
        elif "." in t and rules.NUMERIC_DOT_RE.match(t):
            # 分类号首字母被切掉（实测 652.1 应为 J652.1）。
            # 本面分类号范围固定，补主类字母是有依据的，可以确定地补。
            cls_toks.append((h, main_class + t, ["CLS_LEAD_ASSUMED"], []))
        elif rules.NUMERIC_RE.match(t):
            # 种次号首字母被读成数字（实测 1935 应为 L935）。
            # 换成哪个字母有歧义，故只取首选并标记。
            fixed, cands = rules.repair_lead(t)
            cut_toks.append((h, fixed, ["CUTTER_LEAD_GUESSED"] if cands else [], cands))
        elif rules.REPAIRABLE_CLASS_RE.match(t) and ("-" in t or "." in t):
            # 类号内部数字位被读成字母（实测 J8-43 -> JO-43）。
            fixed, cands = rules.repair_class_digits(t)
            if fixed != t:
                cls_toks.append((h, fixed, ["CLS_LETTER_ASSUMED"], cands))
            else:
                others.append((h, t))
        else:
            # 真读不出形状，但可能只是「数字位被读成字母」（JOOOL 应为 J000L）。
            # 猜一个回来 —— 原文放进 alts，落库后会出现在 alternatives 里，
            # 界面据此标"待确认"，绝不显示成"正确"。
            g = rules.repair_cutter_digits(t, main_class)
            if g:
                cut_toks.append((h, g, ["CUTTER_DIGIT_FIXED"], [t]))
            else:
                others.append((h, t))
    return cls_toks, cut_toks, others


def pair_tokens(cls_toks, cut_toks, max_d: int = MAX_PAIR_D,
                skip_cost: float = SKIP_COST):
    """两列按 x 位置做单调对齐（动态规划，全局最优）。

    比「逐对找最近邻」稳：贪心会让前面的 class 抢走本该属于后面 class 的 cutter，
    实测出现 M549 落单、J722.5 配到 L291-2 这类错配。
    这里允许任一侧跳过（代价 skip_cost），因此「落单」和「配对」是在全局尺度上权衡的。
    """
    n, m = len(cls_toks), len(cut_toks)
    if n == 0 or m == 0:
        return [], "none", list(cls_toks), list(cut_toks)

    INF = float("inf")
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            cur = dp[i][j]
            if cur == INF:
                continue
            if i < n and j < m:
                d = abs(cls_toks[i][0].x - cut_toks[j][0].x)
                if d <= max_d and cur + d < dp[i + 1][j + 1]:
                    dp[i + 1][j + 1] = cur + d
                    back[i + 1][j + 1] = ("pair", i, j)
            if i < n and cur + skip_cost < dp[i + 1][j]:
                dp[i + 1][j] = cur + skip_cost
                back[i + 1][j] = ("skip_cls", i, j)
            if j < m and cur + skip_cost < dp[i][j + 1]:
                dp[i][j + 1] = cur + skip_cost
                back[i][j + 1] = ("skip_cut", i, j)

    pairs, un_cls, un_cut = [], [], []
    i, j = n, m
    while (i > 0 or j > 0) and back[i][j] is not None:
        kind, pi, pj = back[i][j]
        if kind == "pair":
            pairs.append((cls_toks[pi], cut_toks[pj]))
        elif kind == "skip_cls":
            un_cls.append(cls_toks[pi])
        else:
            un_cut.append(cut_toks[pj])
        i, j = pi, pj
    pairs.reverse()
    un_cls.reverse()
    un_cut.reverse()
    return pairs, "dp_align", un_cls, un_cut


def build_records(label_hits: List[Hit], spine_hits: List[Hit],
                  main_class: str = rules.MAIN_CLASS_DEFAULT) -> Dict:
    cls_toks, cut_toks, others = classify_hits(label_hits, main_class)
    pairs, how, un_cls, un_cut = pair_tokens(cls_toks, cut_toks)

    entries = [("pair", c, u) for c, u in pairs]
    entries += [("cls_only", c, None) for c in un_cls]

    def sort_key(e):
        c, u = e[1], e[2]
        return min(c[0].x, u[0].x) if u else c[0].x

    entries.sort(key=sort_key)

    records = []
    for i, (kind, c, u) in enumerate(entries, 1):
        hc, tc, fc, alts = c
        if u:
            hu, tu, fu, ualts = u
            records.append({
                "index": i, "kind": "pair",
                "x": round((hc.x + hu.x) / 2, 1),
                "call_no": f"{tc}/{tu}",
                "complete": True, "flags": fc + fu,
                "cls": tc, "cutter": tu,
                "cls_alts": [a for a in alts if a != tc],
                "cutter_alts": [a for a in ualts if a != tu],
                "cls_at": round(hc.x, 1), "cutter_at": round(hu.x, 1),
                "cls_score": round(hc.score, 2), "cutter_score": round(hu.score, 2),
                "title_text": "", "title_raw": [],
            })
        else:
            records.append({
                "index": i, "kind": "cls_only",
                "x": round(hc.x, 1),
                "call_no": tc,
                "complete": False, "flags": fc + ["CLS_ONLY"],
                "cls": tc, "cutter": None,
                "cls_alts": [a for a in alts if a != tc],
                "cls_at": round(hc.x, 1), "cutter_at": round(hc.x, 1),
                "cls_score": round(hc.score, 2), "cutter_score": None,
                "title_text": "", "title_raw": [],
            })

    # 书脊带的文字按 x 就近挂到记录上（弱关联，仅供交叉校验 / 人工核对）。
    # 按变体各自去重后再合并：两路对同一行的不同读法（腰故/腰鼓）都保留，
    # 书名子串口径下宁多勿漏。
    spine_only = []
    by_var: Dict[str, List[Hit]] = {}
    for g in spine_hits:
        by_var.setdefault(getattr(g, "variant", "orig"), []).append(g)
    spine_all: List[Hit] = []
    for hs in by_var.values():
        spine_all.extend(dedup(hs))
    spine_all.sort(key=lambda h: h.x)
    for g in spine_all:
        best, best_d = None, float("inf")
        for r in records:
            d = abs(r["x"] - g.x)
            if d < best_d:
                best, best_d = r, d
        if best is not None and best_d <= C.ATTACH_MAX:
            best["title_raw"].append((round(g.x, 1), round(g.score, 2), g.text,
                                      round(getattr(g, "h", 0.0) or 0.0, 1)))
        else:
            spine_only.append({"x": round(g.x, 1), "score": round(g.score, 2),
                               "text": g.text})
    # 书名结构化：剔除作者/出版社行后拼接（子串口径，宁多勿漏），
    # 比直接整串拼接的严格命中率高得多（41% → 目标 60%+）
    for r in records:
        r["title_concat"] = "".join(t for _, _, t, *_ in r["title_raw"])
        r["title_text"] = title.extract_title(r["title_raw"])

    return {
        "records": records,
        "pairing": how,
        "unmatched_cutter": [{"x": round(h.x, 1), "text": t} for h, t, _, _ in un_cut],
        "label_other": [{"x": round(h.x, 1), "text": t} for h, t in others
                        if len(t) <= 8],
        "spine_only": spine_only,
    }
