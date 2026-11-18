# -*- coding: utf-8 -*-
"""索书号解析、校验与「有依据的纠正」。

【设计红线】只做有依据的纠正，拿不准的一律标记出来。
理由：把 L935 猜成 I935 的后果是「误报错架」，馆员白跑一趟 —— 比「读不出」更糟。
宁可在结果里标黄转人工，也不要假装读对了。

【中图法索书号结构】
    分类号 / 种次号（著者号）
      J657.32     <- 字母(1~3) + 数字(可带小数) + 可选 -数字
      Z332        <- 「作者姓氏拼音首字母」+ 数字；首字符必须是字母

【本面的强先验（已与馆方确认过：每个架子的分类号范围固定）】
本面所有书的分类号都以 J 开头，而种次号以作者姓氏首字母开头、不会以 J 开头，
两者天然可分 —— 这条规则把「哪块是分类号」从猜测变成了确定。
"""
import re

MAIN_CLASS_DEFAULT = "J"

CLASS_RE = re.compile(r"^[A-Z]{1,3}\d{1,3}(?:\.\d{1,3})?(?:-\d{1,3})?$")
# 种次号末尾允许一位字母：这是「同一著者名下不同作品」的常规写法
# （I247.58/F425A、F425C、Z493A、Z732A、J732.8-43/X822 一类）。
# 2026-10-30 实测 25A3-2：书标带 OCR 把 F425A 读到 score=1.00，但旧正则
# `^[A-Z]\d{1,4}(?:-\d{1,3})?$` 不收尾字母 → 24 条里 18 条丢掉种次号，
# 只剩 I247.58。放宽这一位后：25A3-2 7/24→24/24、25A1-3 18/23→23/23，
# 而 J 基线 1处理.jpg 仍是 31 条 / 28 正确（missed/extra 清单完全不变）。
CUTTER_RE = re.compile(r"^[A-Z]\d{1,4}[A-Z]{0,2}(?:-\d{1,3})?$")

# 「字母 + 4 位数字」在清单里**一条都没有**（13787 个种次号：1 位 14 / 2 位 485 /
# 3 位 12928 / 4 位 0），所以末位一定是尾字母被认成了数字（`M019D` → `M0190`）。
# 每个数字给一个首选，按形近挑；`9` 没有像样的形近字母 → 不猜。
_OVERLONG = re.compile(r"([A-Z])(\d{3})(\d)")
DIGIT_AS_TAIL_LETTER = {"0": "D", "1": "I", "2": "Z", "3": "B", "4": "A",
                        "5": "S", "6": "G", "7": "T", "8": "B"}
"""尾字母允许 2 个（2026-11-16，依据馆方清单：2 个尾字母的真实种次号 589 条，
如 `M449AO`、`C555AB`、`S527AE`；没有 3 个的）。必须和 `spine/parse.py` 那份一致。"""
NUMERIC_RE = re.compile(r"^\d{1,4}(?:-\d{1,3})?$")
NUMERIC_DOT_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3})?(?:-\d{1,3})?$")

# OCR 把字母读成形近汉字（实测：R571 -> 服571）。只用于「首字符」这一位置，
# 而该位置在中图法上必须是字母，因此替换是有依据的。
HANZI_AS_LETTER = {"服": "R", "品": "R", "闷": "R", "固": "R",
                   "印": "R", "氏": "R", "风": "R", "贝": "R"}

# OCR 把字母读成数字（实测：L935->1935、Z775->2775、D705-3->0705-3）。
# 数字到字母存在歧义，因此这里给出的是「候选集合」，不是结论。
DIGIT_AS_LETTER = {"0": "ODQ", "1": "LI", "2": "Z", "3": "BE",
                   "4": "A", "5": "SG", "6": "G", "7": "T", "8": "B", "9": "G"}

# 反向：类号内部「数字位被读成字母」（实测：J8-43 读成 JO-43 —— 圆形的 8/0/6
# 被认成 O/D/Q）。该位在中图法上必须是数字，所以替换是有依据的；
# 但换成哪个数字有歧义，因此返回候选集合，由单调性约束做最终裁决。
LETTER_AS_DIGIT = {"O": "08", "Q": "0", "D": "08", "I": "1", "L": "1",
                   "Z": "2", "S": "5", "G": "6", "T": "7", "B": "8"}

# 猜种次号时只取**首选**（`O` 优先当 `0` 而不是 `8`）。
# 依据：主人 2026-11-07 在 23B-10-2 现场观察的规律 —— 种次号首位是字母、
# 中间是数字、末位可能是字母；中间那几位里 O 几乎总是 0。
LETTER_AS_DIGIT_PICK = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                        "Z": "2", "S": "5", "G": "6", "T": "7", "B": "8"}

# 下面两张表从**全库 1502 条已读出的种次号**统计而来（2026-11-07）：
#   中间位从来没有出现过字母 → 中间必数字；
#   末位字母只有 A 395 / C 68 / B 50 / F 15 / D 6 / E 2，
#   O I S Z G T Q **一次都没有** → 这些必须换回数字；
#   首位字母 Z 620 / F 299 / L 157 / G 102 / H 72 / J 59 …，O 和 I 各 0 次
#   → 首位读到 `0` 蒙 D、读到 `1` 蒙 L，不按形近表顺序蒙 O/I。
TAIL_LETTERS = frozenset("ABCEFHL")          # H、L 来自 23B-10-2 现场真号
DIGIT_TO_HEAD = {"0": "D", "1": "L", "2": "Z", "5": "S", "8": "B"}

# 「类号形状但含杂字母」的可修形态：只含字母/数字/点/横杠，且带结构标记
REPAIRABLE_CLASS_RE = re.compile(r"^[A-Z][A-Z\d.\-]+$")


def repair_class_lead(t: str, main_class: str = MAIN_CLASS_DEFAULT):
    """数字开头的类号候选：判别「首字母被读成数字」还是「首字母整个丢了」。

    必须先过**形近白名单**（DIGIT_AS_LETTER）：主类字母得和首数字是一对
    实测形近（I↔1、O↔0）才允许替换。J 与 7 不是形近 —— 705-3 换成 J05-3
    这种"碰巧像类号"的替换在 J 基线上是灾难（2026-10-29 实测改坏一条）。

    中图法类号点前最多 3 位数字（CLASS_RE 的 \\d{1,3}）。
    前补主类字母后若数字超 3 位（1247.57 → J1247.57，四位），前补不成立；
    此时若「首字符替换为主类字母」能成立（1247.57 → I247.57），走替换。
    两种都可能成立时（652.1：J652.1 / J52.1 都像）返回 None，
    调用方落回原来的前补分支 —— 不引入新猜测。
    """
    if not t or not t[0].isdigit():
        return None
    if main_class not in DIGIT_AS_LETTER.get(t[0], ""):
        return None
    patched = main_class + t[1:]
    if CLASS_RE.match(patched):
        return patched
    return None


def normalize(s: str) -> str:
    """全角转半角、去掉空白、把常见混淆符号归一到索书号字符集。"""
    out = []
    for ch in s:
        o = ord(ch)
        if o == 0x3000:
            out.append(" ")
        elif 0xFF01 <= o <= 0xFF5E:
            out.append(chr(o - 0xFEE0))
        else:
            out.append(ch)
    s = "".join(out)
    s = re.sub(r"\s+", "", s)
    for a, b in (("，", "."), ("、", "."), ("。", "."), ("·", ""), ("⋅", "."),
                 ("／", "/"), ("|", "/"), ("丨", "/"), ("／", "/")):
        s = s.replace(a, b)
    return s


def repair_lead(tok: str):
    """首字符是数字或汉字时的修复尝试。返回 (首选结果, 全部候选字母列表)。

    该位置必须是字母（中图法规定），所以「这里不该是数字」是确定的；
    但「换成哪个字母」有歧义，因此同时把候选一并交出，由下游决定是否采信。
    """
    if not tok:
        return tok, []
    c = tok[0]
    cands = ""
    if c in HANZI_AS_LETTER:
        cands = HANZI_AS_LETTER[c]
    elif c.isdigit():
        cands = DIGIT_AS_LETTER.get(c, "")
    if not cands:
        return tok, []
    return cands[0] + tok[1:], list(cands)


def repair_class_digits(tok: str):
    """类号内部「数字位被读成字母」的修复候选。返回 (首选, 全部候选列表)。

    实测案例：J8-43 被读成 JO-43（O 位必须是数字）。
    只做**单字符**替换；替换后必须整体满足分类号形态才算候选。
    首选只是候选之一，最终由单调性约束裁决（correct.py）。
    """
    if not tok or len(tok) < 3:
        return tok, []
    if CLASS_RE.match(tok):
        return tok, []          # 已经合法，不需要修
    chars = list(tok)
    cands = []
    for i, ch in enumerate(chars):
        if i == 0 or ch not in LETTER_AS_DIGIT:
            continue
        for d in LETTER_AS_DIGIT[ch]:
            t2 = "".join(chars[:i] + [d] + chars[i + 1:])
            if CLASS_RE.match(t2) and t2 not in cands:
                cands.append(t2)
    if not cands:
        return tok, []
    return cands[0], cands


def looks_like_class(tok: str) -> bool:
    return bool(CLASS_RE.match(tok))


def looks_like_cutter(tok: str) -> bool:
    """像不像种次号。4 位数字的**不算** —— 那种要走 repair（会标「待确认」）。"""
    if not CUTTER_RE.match(tok):
        return False
    return not _OVERLONG.fullmatch(tok.partition("-")[0])


def repair_cutter_digits(tok: str, main_class: str = MAIN_CLASS_DEFAULT):
    """种次号里「数字位被读成字母」→ 猜一个合法号回来。猜不出返回 None。

    2026-11-07 主人拍板：**猜错了也比空着好**。形状依据是他现场观察的规律
    （首位字母 / 中间数字 / 末位可能是字母），不是凭空规定：
        `JOOOL` → `J000L`、`JOOOB` → `J000B`、`JOOOH` → `J000H`
        （三条真值已用原图肉眼核对过，只差 O↔0）
    首位读到数字时，只有**唯一候选**才猜（1→I/L、0→O/D 有歧义 → 不猜）。
    """
    if not tok or len(tok) < 3:
        return None
    body, sep, aux = tok.partition("-")
    over = _OVERLONG.fullmatch(body)
    if over:                                          # 末位数字其实是尾字母
        letter = DIGIT_AS_TAIL_LETTER.get(over.group(3))
        if not letter:
            return None
        cand = f"{over.group(1)}{over.group(2)}{letter}" + (f"-{aux}" if sep else "")
        return cand if CUTTER_RE.match(cand) else None
    if CUTTER_RE.match(tok):
        return None
    if len(body) < 3:
        return None

    head, rest = body[0], body[1:]
    if head.isdigit():
        letters = DIGIT_AS_LETTER.get(head, "")
        if not letters:
            return None
        # 主人 2026-11-07：「猜不准也得蒙一个」。先按实测频率挑（0→D、1→L），
        # 挑中主类字母才退回避选（种次号不以本面主类开头）。
        pick = DIGIT_TO_HEAD.get(head) or letters[0]
        if pick == main_class or pick not in letters:
            pick = ([c for c in letters if c != main_class] or list(letters))[0]
        head = pick
    elif not (head.isalpha() and head.isascii()):
        return None
    if head == main_class:
        return None

    last, middle = rest[-1], rest[:-1]
    if not middle:
        return None

    out = []
    for ch in middle:
        if ch.isdigit():
            out.append(ch)
        elif ch in LETTER_AS_DIGIT_PICK:
            out.append(LETTER_AS_DIGIT_PICK[ch])
        else:
            return None

    if last.isdigit():
        out.append(last)
    elif last in TAIL_LETTERS:
        out.append(last)
    elif last in LETTER_AS_DIGIT_PICK:
        out.append(LETTER_AS_DIGIT_PICK[last])
    elif last.isalpha() and last.isascii():
        out.append(last)
    else:
        return None

    cand = head + "".join(out) + (f"-{aux}" if sep else "")
    return cand if CUTTER_RE.match(cand) else None


def pick_class_cutter(tokens, main_class=MAIN_CLASS_DEFAULT):
    """从一组文本块里选出分类号与种次号，并给出「是不是完整索书号」。

    返回 dict：
      cls / cutter : 选中的两块（已 normalize）
      cls_alts     : 分类号的其它候选（歧义时）
      cutter_alts  : 种次号的其它候选（首字符歧义时）
      flags        : 可疑标记
      complete     : 分类号与种次号是否都拿到
    """
    cls = cutter = None
    cls_alts, cutter_alts = [], []
    flags = []

    toks = [normalize(t) for t in tokens if normalize(t)]

    # 1) 分类号：以主类字母开头且形如分类号 —— 本面这条几乎总是对的
    for t in toks:
        if t.startswith(main_class) and looks_like_class(t):
            cls = t
            break

    # 2) 种次号：形如「字母+数字」且不以主类字母开头
    for t in toks:
        if looks_like_cutter(t) and not t.startswith(main_class):
            cutter = t
            break

    # 3) 兜底一：分类号首字母被切掉（实测 652.1 应为 J652.1）
    if cls is None:
        for t in toks:
            if NUMERIC_DOT_RE.match(t) and "." in t:
                cls = main_class + t
                flags.append("CLS_LEAD_ASSUMED_MAIN_CLASS")
                break

    # 4) 兜底二：种次号首字母被读成数字或汉字（实测 1935 -> L935）
    if cutter is None:
        for t in toks:
            if NUMERIC_RE.match(t):
                fixed, cands = repair_lead(t)
                if cands:
                    cutter = fixed
                    cutter_alts = cands
                    flags.append("CUTTER_LEAD_GUESSED")
                    break

    if cls is None:
        flags.append("CLS_MISSING")
    if cutter is None:
        flags.append("CUTTER_MISSING")

    return {
        "cls": cls,
        "cutter": cutter,
        "cls_alts": cls_alts,
        "cutter_alts": cutter_alts,
        "flags": flags,
        "complete": bool(cls and cutter),
    }


def compose(picked) -> str:
    """拼成 `分类号/种次号`；缺一半时只输出拿到的那一半。"""
    if picked["cls"] and picked["cutter"]:
        return f'{picked["cls"]}/{picked["cutter"]}'
    return picked["cls"] or picked["cutter"] or ""


# ─────────────────────────────────────────────────────────────
# 索书号排序（唯一实现；correct.py / report.py 从这里 import）
#
# 中图法是层次十进制：类号数字**逐位比较**，不是按数值。
#   H314 < H32（第 2 位 1<2）、J8 < J80（短串在前）、J722.5 < J80（J7 < J8）。
# 特殊符号先后：无符号 < `-`(总论复分) < `(`(国家) < `=`(时代) < `:`(组配) < 数字。
#   本地馆口径（大连）：`-` 排在 `0` 之前，所以 F-53 < F0、O4-09 < O4-1。
# 种次号：字母 A→Z、数字逐位；`/`(卷次)、`-`(版本)、`·`(版次) 按其后数字，
#   同现时按 / → - → · 的次序参与比较。
# 册次 (1)(2)(3) 只区分复本，比较前剥掉（复本判为相等，对单调性检查零影响）。
#
# 依据：《中图法》排架通则 + 大连民族大学图书馆《排架方法》；
# `J8 < J80` 由中图法第五版类目表（J8 上位类 → J80 下位类）与逐位比较双重确认。

SORT_RULE = "dalian-default"

# 字符权重：串尾(隐含,即前缀在前) < 符号 < 数字(逐位) < 字母。
# 小数点排在符号之后、数字之前：J218 < J218-43 < J218.5 < J219。
_SYM_RANK = {"-": 1, "(": 2, "=": 3, ":": 4, ".": 5}

_CUTTER_SEG_RE = re.compile(r"([/\-·])(\d+)")


def _char_ranks(s: str):
    out = []
    for ch in s:
        if ch in _SYM_RANK:
            out.append(_SYM_RANK[ch])
        elif ch.isdigit():
            out.append(10 + ord(ch) - 48)
        elif "A" <= ch <= "Z":
            out.append(100 + ord(ch))
        else:
            out.append(999)        # 认不出的字符：沉底，不报错
    return tuple(out)


def _cutter_key(cutter: str):
    """种次号键：(主体逐位, 卷次/, 版本-, 版次·)。缺失段记 0（无后缀排在前）。"""
    if not cutter:
        return ((), 0, 0, 0)
    m = re.search(r"[/\-·]", cutter)
    base = cutter if not m else cutter[: m.start()]
    rest = "" if not m else cutter[m.start():]
    vol = ver = ed = 0
    for sep, num in _CUTTER_SEG_RE.findall(rest):
        n = int(num)
        if sep == "/":
            vol = vol or n
        elif sep == "-":
            ver = ver or n
        else:
            ed = ed or n
    return (_char_ranks(base), vol, ver, ed)


def sort_key(call_no: str):
    """`分类号/种次号` 的全序键（规则 dalian-default，见上方注释）。

    空串 / 完全不可解析的输入排在最后（首元素 1），结构恒定、可互比。
    """
    s = call_no or ""
    out = []
    for ch in s:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:      # 全角转半角
            ch = chr(o - 0xFEE0)
        out.append(ch)
    s = re.sub(r"\s+", "", "".join(out)).upper()
    if not s:
        return (1, (), ((), 0, 0, 0))
    cls, _, cutter = s.partition("/")
    # 册次只出现在种次号末尾；类号里的 (516) 是国家区分号，不能剥
    cutter = re.sub(r"\(\d+\)$", "", cutter)
    return (0, _char_ranks(cls), _cutter_key(cutter))


def norm_callno(s: str) -> str:
    """比对用规范化：去掉册次 (1)/(2)、去掉空白、统一大写。"""
    s = normalize(s or "")
    s = re.sub(r"\(\d+\)", "", s)
    return s.upper()


def counters(records, truth_books):
    """统计「有多少本索书号完全正确」。

    用**多重集匹配**（Counter 交集）而不是序列对齐：
      · 索书号错一个字符就是错，所以不做部分匹配；
      · 也不看位置 —— 序列对齐（difflib）是启发式的，会因为开头一处错位
        而把后面本来正确的条目也判成未匹配（实测把 23 本压成 22 本）。
    多重集交集是「读数正确数」最不含糊的口径。
    另外单独给出「分类号正确数」这个更宽松的参考口径。
    """
    from collections import Counter

    pred = [norm_callno(r.get("call_no", "")) for r in records if r.get("call_no")]
    gold = [norm_callno(b.get("call_no", "")) for b in truth_books]

    matched = sum((Counter(gold) & Counter(pred)).values())
    total = len(gold)

    # 更宽松的口径：只看「/」前面的分类号
    pred_c = [p.split("/")[0] for p in pred]
    gold_c = [g.split("/")[0] for g in gold]
    matched_cls = sum((Counter(gold_c) & Counter(pred_c)).values())

    cp, cg = Counter(pred), Counter(gold)
    return {
        "truth_total": total,
        "pred_total": len(pred),
        "matched": matched,
        "match_rate": round(matched / total, 3) if total else 0.0,
        "matched_cls": matched_cls,
        "cls_rate": round(matched_cls / total, 3) if total else 0.0,
        "missed": sorted((cg - cp).elements()),
        "extra": sorted((cp - cg).elements()),
    }
