# -*- coding: utf-8 -*-
"""索书号 / 书名的文本归一与相似判定（纯函数，不碰 IO、不碰库）。

放在 domain 里是因为**两边都要用**：基础设施层拿它建索引，接口层拿它判断
"清单题名能不能覆盖识别题名"。写在任一边都会让另一边反向依赖。
"""
import re
from typing import Optional, Tuple

# 尾部卷次 / 册次：`(27)`、`(1)1`、`（2）`。它们决定"是这一种里的哪一卷"，不能随便丢。
_TAIL_VOL = re.compile(r"[（(]\s*(\d+)\s*[)）]\s*(\d*)\s*$")
_ANY_PAREN = re.compile(r"[（(]\s*\d+\s*[)）]\s*\d*")
_SPACES = re.compile(r"\s+")
_PUNCT = " \t·．.,，。:：;；、/\\-—_()（）[]【】《》\"'“”‘’"


def clean(raw) -> str:
    """统一大小写、全角括号、多余空格。只用于比较，不写回库里。"""
    t = str(raw or "").strip().upper()
    t = t.replace("（", "(").replace("）", ")").replace("\u3000", " ")
    return _SPACES.sub(" ", t)


def split_call(raw) -> Tuple[Optional[str], str]:
    """`I247.58/F425A (27)` → (`I247.58/F425A`, `(27)`)。

    分隔符统一成斜杠（识别那边是 `/`，清单那边是空格）。
    """
    t = clean(raw)
    if not t:
        return None, ""
    vol = ""
    m = _TAIL_VOL.search(t)
    if m:
        vol = f"({m.group(1)}){m.group(2)}"
        t = t[:m.start()].strip()
    if not t:
        return None, vol
    if "/" in t:
        t = re.sub(r"\s*/\s*", "/", t)
    else:
        t = t.replace(" ", "/")
    return t or None, vol


def norm_vol(raw) -> str:
    """卷次只留数字和括号：`( 27 )` → `(27)`，`（1）1` → `(1)1`。"""
    t = clean(raw)
    if not t:
        return ""
    m = _ANY_PAREN.search(t)
    if not m:
        return ""
    return re.sub(r"\s+", "", m.group(0).replace("（", "(").replace("）", ")"))


def norm_call_no(raw) -> Optional[str]:
    """整串归一：`I206.6 G543` → `I206.6/G543`；带卷次的把卷次去掉。

    只用于比较。库里存的仍是识别原文，不改。
    """
    base, _vol = split_call(raw)
    return base


def _compact(s: str) -> str:
    return "".join(ch for ch in str(s or "") if ch not in _PUNCT).upper()


def title_similar(ocr: Optional[str], catalog: Optional[str]) -> bool:
    """识别题名和清单题名像不像同一本。空的那个不算数（没得比就不覆盖）。

    为什么需要它：清单里一个索书号可能只登记了在馆的那一卷，而架上是整套书的不同卷
    （实测 `I247.58/F425A` 清单只有《剑来.3.清梦压星河》，架上是第 27~41 卷）。
    完全不像的时候照抄清单，会把整排书标成同一本 —— 比识别错得更离谱。
    """
    a, b = _compact(ocr or ""), _compact(catalog or "")
    if not a or not b:
        return False
    if a in b or b in a:                 # 识别常缺字：`大院` / `乔家大院`
        return True
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


# ── 种次号候选（2026-11-08）────────────────────────────────────
_DIGIT_TO_HEAD = {"0": "D", "1": "L", "2": "Z", "5": "S", "8": "B"}
"""首位数字被读成字母时的形近替换（按全库实测频率）。

和 `spine/parse.py` 的 `DIGIT_TO_HEAD` 是同一张表 —— 那边负责**解析**
（决定采用哪个号），这边只负责**列候选给人点**。两边要一起改，
`tests/test_cutter_guess.py` 里有断言盯着。
"""

_CUT_SHAPE = re.compile(r"^[A-Z]\d{1,4}[A-Z]{0,2}(?:-[0-9A-Z]{1,4})?$")

# 段**内部**的种次号形状。和 `_CUT_SHAPE` 的区别只在这里：那个要求整段都是号，
# 这个允许号被别的字夹住（`海南S177社`）。数字固定 3~4 位是刻意的 ——
# `I1 That Is` 里只有 1 位，`I712` 这种 3 位但其实是分类号的情况靠"必须含中文"挡。
_GLUED_UNIT = re.compile(r"[A-Z]\d{3,4}[A-Z]{0,2}")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def cutter_in_glued(text) -> tuple:
    """从「中文和号粘在同一段」的文字里抠出像种次号的片段（去重、按出现顺序）。

    为什么需要：书脊上出版社小字和种次号印在同一竖列时，OCR 的检测框会把两段并成
    一个（实测 `32A-3-2` 第 12 本读出 `海南S177社`，同一本的另一复本却是独立的 `S177`）。
    放大 2×/3×、旋转 90°、只裁半宽都分不开（见 HANDOFF §6），只能在文字层面捞。

    **必须含中文才捞**：`I712.45` 这种干净的分类号单独成段时不进来，否则会被抠成
    `I712` 冒充种次号。纯数字段、纯字母段一律不看。
    """
    t = clean(text)
    # 至少两个字的中文才算"一段话"。一个字的（`三G898.3` 里的「三」）多半是杂字，
    # 拿它当"含中文"会把分类号 `G898` 抠出来冒充种次号（实测踩到过）。
    if not t or len(_CJK.findall(t)) < 2:
        return ()
    out = []
    for m in _GLUED_UNIT.finditer(t):
        v = m.group(0)
        if v not in out and _CUT_SHAPE.match(v):
            out.append(v)
    return tuple(out)


def _lev(a: str, b: str) -> int:
    """编辑距离（只用于给候选排序，几十个号，不值上库）。"""
    if a == b:
        return 0
    if not a or not b:
        return len(a) or len(b)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def pick_nearest(cands, pool):
    """从抠出来的候选里挑一个最靠得住的。

    `pool` 是 `{号: (次数, 分类号)}` —— 同格已经读出来的号。按这个顺序比：
      ① 同分类号里出现过 ② 全格出现次数多 ③ 编辑距离最近 ④ 字母相同优先。
    一个都对不上（`dist > 1` 且一次没出现过）就返回 None —— 凭空造号比空着糟。
    """
    best, best_key = None, None
    for v in cands:
        n, cls_hit = pool.get(v, (0, 0))
        dist = min((_lev(v, k) for k in pool), default=9)
        key = (-cls_hit, -n, dist, 0 if v[:1] in {k[:1] for k in pool} else 1, v)
        if best_key is None or key < best_key:
            best, best_key = v, key
    if best is None:
        return None
    if pool.get(best, (0, 0))[0] == 0 and best_key[2] > 1:
        return None
    return best


def cutter_candidates(texts, limit: int = 6):
    """从**这本书读到的原文**里推出「可能是种次号」的候选（已修成形近字母）。

    只用于改号时给人点：不参与判定、不改数据、**不需要馆藏范围**（不是去库里搜）。
    实测：`1243` → `L243`、`1520` → `L520`、`12475` → `L2475`。
    书名、汉字、`(27)` 这类一律不进候选 —— 不合正则的在这里就被挡掉。

    为什么要有它：解析只留「最优」那个号，被丢掉的那块（比如 `1243`）其实
    也是人眼能认出来的线索；现场 `I247.59/L2475` 的真实号是 `L243`。
    """
    out = []
    glued = []                       # 从"粘连段"里捞的，排在纯形态候选后面
    for raw in texts or ():
        t = clean(raw).strip(".,;:'\"()[]{}<> ")
        if not t:
            continue
        cand = None
        if _CUT_SHAPE.match(t):
            cand = t
        elif t.isdigit() and len(t) in (3, 4, 5):
            head = _DIGIT_TO_HEAD.get(t[0])
            if head:
                cand = head + t[1:]
                if not _CUT_SHAPE.match(cand):
                    cand = None
        if cand:
            if cand not in out:
                out.append(cand)
            continue
        # 整段不是号，但号可能被出版社名裹住了（`海南S177社`）——
        # 2026-11-09：识别层已经会在收尾时兜底填上，这里也列出来，
        # 让**已有的旧读数**不必重拍就能点到（候选是每次请求现算的）。
        for v in cutter_in_glued(t):
            if v not in glued and v not in out:
                glued.append(v)
    return (out + glued)[:limit]
