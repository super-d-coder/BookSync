# -*- coding: utf-8 -*-
"""把一本书读到的文字，解析成「分类号 / 种次号 / 书名」。

【边界】这里只做**形状识别**，不做任何业务判断：
    · 不做单调性纠错（那是业务层拿整面的序列去做的事）；
    · 不拿馆方库比对（业务层才有库）；
    · 拿不准就留空，让 business 层去标黄。
唯一允许的"修"是把 OCR 的形近字换回来（I 读成 1），因为它在**给定主类字母**下
是确定的，不是猜。猜错的代价是误报错架，比读不出更糟。

【中图法索书号的形状】
    J657.32     分类号：字母(1~3) + 数字(可带小数) + 可选 -数字
    D582        种次号：字母 + 数字，可带一位尾字母（F425A）、可带 -数字
    (4)         册次，不是号 —— 进 fragments
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

CLASS_RE = re.compile(r"^[A-Z]{1,3}\d{1,3}(?:\.\d{1,3})?(?:-[0-9A-Z]{1,3})?$")
"""分类号：`I247.57`、`J8-43`、`I247.5-1A`。

辅助号那段和种次号同一个坑（2026-11-07）：原来只认纯数字，
`I247.5-1A` 这种带字母的辅助区分号会被拒。"""
CUTTER_RE = re.compile(r"^[A-Z]\d{1,4}[A-Z]{0,2}(?:-[0-9A-Z]{1,4})?$")
"""种次号：`C591`、`C591A`、`C591-1`、`C591-1A`。

★ 2026-11-08 修：尾字母从「最多 1 位」放到「最多 2 位」。
依据不是猜：馆方 `3.4阅览室图书每列索书号--条形号.xlsx` 全表 **11248 个号**统计，
两位尾字母的真号有 **92 条**（`F533AG`、`N677AG`、`R961BE-2`、`D675BC-2`…），
现场 `I565.44` 那格的 `H895AB`/`S527CP` 就是这一族（著者号 + 同著者区分号）。
改前 10695/11067 命中，改后 10782/11067，**涨 87 条、0 条被改坏**（影子对比实测）。
索书号的「书次号」是各馆馆规、不是国标，形状只能按本馆全集定 —— 详见
`docs/refactor/01-已核实的事实.md`。

★ 2026-11-07 修：辅助号那段原来只认纯数字（`-` 后面 1~3 位数字），
于是 `C591-1A` 整条被拒、这本书的种次号直接读不出（现场 `25B-10-4` 第 4、5 本，
片段里明明有 `C591-1A`，`call_no` 却是 None）。中图法的辅助区分号本来就带字母，
改成「1~4 位 数字或大写字母」。实测 scan07 的有号数 **31 → 34**。"""

# 卷次/册次：书标上的 `(27)`、`(1)1`、`(1)-(4)` 那一行。
# 它是索书号的**一部分**（馆方清单里就写成 `J657.32/Z332 (1)`），
# 同一著者的 15 卷书如果丢了它，15 本会读成 15 个一模一样的号 ——
# 既没法对账，人也看不出这是第几卷。2026-10-30 之前这里把括号一起 strip 掉，
# 卷次变成纯数字后被静默丢弃（连 fragments 都没进），已改。
VOLUME_RE = re.compile(r"^\(\d{1,3}\)\d{0,3}(?:-\d{1,3})?$")

_CLASS_CACHE: dict[str, re.Pattern] = {}


def class_re(main_class: str) -> re.Pattern:
    """**给定主类字母**的严格类号形状：主类 + 数字 + 可选小数 + 可选 -数字。

    为什么不能直接用 CLASS_RE：它允许前 1~3 位任意字母，于是 OCR 把
    `J657.32` 读成 `JOO7.32`、把 `J8-43` 读成 `JO43` 时都会被当成合法类号
    —— 输出一个**看起来很像真的错误号**，比留空糟得多（对账会同时报"缺"
    和"多"两条假记录）。主类字母是调用方给的先验，就该当成硬约束。
    """
    pat = _CLASS_CACHE.get(main_class)
    if pat is None:
        # ★ 2026-11-08：数字段改为可选 —— 中图法**一级类目可以只有字母**
        # （`B`、`C`、`I`、`J`、`K`、`O`、`T`…），馆藏里 `B / L332`、`C / L945`
        # 这种写法很多。原来强制要求至少 1 位数字，整格这类书的分类号会是空。
        # 2026-11-08 按馆藏 11248 条实测放宽（原来只认 `字母+数字.数字` 一种）：
        #   · `B-49`、`C8-43`     —— 字母后直接跟复分号
        #   · `D922.291.914`      —— 点数超过一段（馆藏 4000+ 条是这种）
        #   · `H319.4:I106`       —— 中图法的**冒号组配号**，H 类英语读物成片出现
        #   · `B82-095.61`        —— 复分号后再带小数
        # 这几类原来整条不认，表现为「分类号空、整本无号」。
        # `[A-Z]?`：中图法 T 大类下有两位主类（TB/TD/TP/TN…），只传 `T`
        # 时 `TB312` 原来整条不认 —— 理工院校 T 类占最大头（馆藏 3832 条）。
        # 数字段放到 4 位：馆藏有 `K835.6161`、`A1712.45` 这种写法。
        # 两个分支：
        #   ① `TP311.138AC`、`TP311.138AC-43` —— 细分号（带小数点）后跟两个
        #      字母的区分号，计算机书成片出现（馆藏 700+ 条）。**要求带点**，
        #      否则 `H895AB` 这种著者号会被误当类号。
        #   ② 其余常规写法。
        M = re.escape(main_class)
        pat = re.compile(
            rf"^(?:{M}[A-Z]?\d{{1,4}}(?:\.\d{{1,4}}){{1,3}}[A-Z]{{2}}"
            rf"(?:-[0-9A-Z]{{1,3}})?"
            rf"|{M}[A-Z]?(?:\d{{1,4}}(?:\.\d{{1,4}}){{0,3}})?"
            rf"(?:-[0-9A-Z]{{1,3}}(?:\.\d{{1,4}})?)?"
            rf"(?::[0-9A-Z][0-9A-Z.]{{0,12}})?)$")
        _CLASS_CACHE[main_class] = pat
    return pat

# OCR 把首字母读成数字。只允许「主类字母与首数字是实测形近对」才替换：
# I↔1、O↔0、J 与 7 不是形近 —— 拿 J 去替换 705-3 在 J 基线上是灾难（历史教训）。
DIGIT_AS_LETTER = {"1": "IL", "0": "OD", "2": "Z", "5": "S", "8": "B"}

# 反向：种次号的**数字位**被读成字母（O/0 是最高频的一对）。
# 只收实测出现过的形近对；一个字母换哪个数字有歧义，所以只给首选。
LETTER_AS_DIGIT = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                   "Z": "2", "S": "5", "G": "6", "T": "7", "B": "8"}

# ── 下面两张表是**从 1502 条已读出的种次号统计出来的**，不是拍脑袋 ──
# 统计口径：`select cutter_raw from observations`（2026-11-07，全库 1502 条全部合法）
#
# 实测：中间位**从来没有出现过字母**（1502/1502 都是数字）→ 中间必数字，硬规律。
# 实测末位字母只有：A 395 / C 68 / B 50 / F 15 / D 6 / E 2；
#   **O I S Z G T Q 一次都没有** → 这些必须换回数字，不能当尾字母。
#   H、L 是 23B-10-2 现场核出来的真号（J000H / J000L），在这里补进去。
_TAIL_LETTERS = frozenset("ABCEFHL")

# 实测首位字母：Z 620 / F 299 / L 157 / G 102 / H 72 / J 59 / W 51 / C 47 …
#   **O 和 I 一次都没当过首位**（各 0 次）
# 所以首位读到数字时，`0` 蒙 `D`（不是 O）、`1` 蒙 `L`（不是 I）—— 按频率，不按形近表顺序。
DIGIT_TO_HEAD = {"0": "D", "1": "L", "2": "Z", "5": "S", "8": "B"}

_NORM = {"，": ",", "。": ".", "．": ".", "／": "/", "－": "-", "—": "-", "–": "-",
         "：": ":", "（": "(", "）": ")", "【": "", "】": "", "《": "", "》": ""}


def normalize(s: str) -> str:
    """全角转半角 + 去掉常见噪声符号。**不删字母数字**。"""
    out = []
    for ch in s or "":
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:            # 全角 ASCII
            ch = chr(o - 0xFEE0)
        ch = _NORM.get(ch, ch)
        if ch.isprintable() and ch not in " \t\u3000":
            out.append(ch)
    return "".join(out)


def split_tokens(texts: Iterable[str]) -> list[str]:
    """把「J657.32/M549」这种粘连块拆开；顺带把 (1)(2) 这类册次单独留成碎片。"""
    out: list[str] = []
    for t in texts:
        t = normalize(t)
        if not t:
            continue
        # 中文尾巴粘着号：「北京十月文J170」→ 「北京十月文」+「J170」、
        # 「北京出1247.57」→ 「1247.57」。实测 23B-10-2 有两本整本无号，
        # 就是号被书名/出版社吞进去了 —— 这不是读不出，是切不开。
        # 只在**尾巴**切，且要求前缀里真有汉字，避免把正常号切碎。
        m = re.search(r"([A-Z][A-Z0-9]{0,6}(?:-[0-9A-Z]{1,4})?|\d{1,4}\.\d{1,3})$", t)
        if m and m.start() > 0 and any("\u4e00" <= ch <= "\u9fff" for ch in t[:m.start()]):
            tail = m.group(1)
            head = t[:m.start()]
            if head:
                out.append(head)
            t = tail
        # ★ 2026-11-08：类号与书次号**粘连**（馆方录入少了一个空格）：
        # `B516.47N677K-2`、`I247.57X892`、`K204.1S703`。整串当成一个 token
        # 时两边都不匹配，整本无号；这里切成两块再各自判形。
        m2 = re.match(r"^([A-Z]{1,3}\d{1,3}(?:\.\d{1,3})?(?:-\d{1,3})?)"
                      r"([A-Z]\d{1,4}[A-Z]{0,2}(?:-[0-9A-Z]{1,4})?)$", t)
        if m2:
            out.extend([m2.group(1), m2.group(2)])
            continue
        for part in re.split(r"[/|\\]", t):
            part = part.strip(".,;:'\"()[]{}<>")
            if part:
                out.append(part)
    return out


def as_class(tok: str, main_class: str) -> str | None:
    """能不能当分类号。返回解析后的字符串（可能做过形近替换）。"""
    if not tok:
        return None
    strict = class_re(main_class)
    if strict.match(tok):
        return tok
    # 首字母被读成数字：I247.58 -> 1247.58
    first = tok[0]
    # 长度 >= 2：裸 `1` 不许被修成类号 `I`（2026-11-08，class_re 允许纯字母类号
    # 之后，单个 `1` 会变成 `I`，把册次残片显示成分类号）。
    # **纯数字不许修成类号**：`1520` 这种 4 位纯数字更可能是种次号丢了首位字母
    # （`L520`，L 被读成 1），修成 `I520` 就变成假分类号 —— 真种次号永远读不出，
    # 书名也查不到（2026-11-08 现场 `I247.59` 那格第 10 本）。纯数字交给
    # `repair_cutter_digits` 的「首位替换」处理。`1247.59` 这种带点的不受影响。
    if len(tok) >= 2 and not tok.isdigit() and first.isdigit() \
            and main_class in DIGIT_AS_LETTER.get(first, ""):
        patched = (main_class + tok[1:]).replace(",", ".")
        if strict.match(patched):
            return patched
    # 逗号当成小数点：J657,32
    if tok.startswith(main_class):
        patched = tok.replace(",", ".")
        if strict.match(patched):
            return patched
    return None


def as_cutter(tok: str, main_class: str) -> str | None:
    # 2026-11-08：原来用 `tok.startswith(main_class)` 一律拒 —— 但著者号首字母
    # 恰好等于主类字母的情况很多（馆藏 `C912.1/C289C`、`B-49/D951A`），
    # 整类书会丢种次号。现在只拒「完整的类号形状」，其余交给下面的形状判断。
    if not tok or class_re(main_class).match(tok):
        return None
    if CUTTER_RE.match(tok):
        return tok
    # 种次号首字母被读成数字：Z479 -> 2479、Z726 -> 2726（实测 25A-1-3 三本全中）。
    # 中图法种次号首字符**必定是字母**，所以这里可以修；但只在候选唯一时才修
    # （1 可能是 I 也可能是 L、0 可能是 O 也可能是 D → 那是猜，不修）。
    first = tok[0]
    if first.isdigit():
        letters = DIGIT_AS_LETTER.get(first, "")
        # 至少 3 个字符才修：`27` 这种多半是卷次 `(27)` 掉了括号，不是种次号。
        # （这条是补出来的：不加长度限制，卷次 `(27)` 会被修成 `Z7` 当成种次号，
        #   25A-3-2 上 15 卷书全部变成 I247.58/Z7、Z9 这种假号。）
        if len(letters) == 1 and len(tok) >= 3:
            patched = letters + tok[1:]
            if CUTTER_RE.match(patched):
                return patched
    # 2026-11-07：静默吃掉 OCR 噪声。种次号里**不存在**小数点（小数点只出现在
    # 分类号，比如 I247.57），所以 `L.204`、`L,204`、`L 204` 里的点/逗号/空格
    # 一定是噪声，清掉就是真号。现场反馈"25B-10-4 第 33 本只读到 I253.7、
    # 种次号没了"，就是 `L.204` 这种被正则拒掉。
    patched = (tok.replace(",", "").replace(".", "").replace(" ", "")
                  .replace("·", "").replace("。", ""))
    if CUTTER_RE.match(patched):
        return patched
    return None


def repair_cutter_digits(tok: str, main_class: str,
                         head_hint: str | None = None) -> str | None:
    """种次号里「数字位被读成字母」→ 猜一个合法号回来。猜不出返回 None。

    ★ 2026-11-07 主人拍板（`23B-10-2` 现场）：**猜错了也比空着好**。
    依据是中图法种次号的形状，不是自由发挥：
        首位  只能是字母（读到数字时按 DIGIT_AS_LETTER 猜，**候选唯一才猜**）
        中间  只能是数字（读到字母时按 LETTER_AS_DIGIT 换回，O→0 是最高频的一对）
        末位  可能是字母（`H958A`/`J000B`/`J000H`/`J000L` 都是真号）→ 保留
              —— 但末位若是 O/I/S/Z/G/T/D/Q 这种"数字形近字母"，换回数字
                 （书标上没人拿 O 当尾字母，`JOOO` 的真值是 `J000` 不是 `J00O`）

    实测：`JOOOL → J000L`、`JOOOB → J000B`、`JOOOH → J000H`（三条真值已肉眼核对）。
    **猜出来的一律带 `guessed_from`（原文），界面标「待确认」，不静默当正确。**
    """
    if not tok:
        return None
    # 整串纯数字 = 首位字母整个丢了（实测 `57` 是 `J57` 掉了首位）。
    # 补哪个字母用**本格已读出的首字母**（同一排的号通常同段）；
    # 没有上下文就先不补 —— 纯随机补只会造脏数据。
    if tok.isdigit() and head_hint:
        # ★ 2026-11-08 二次修正（25A-1-2 现场，obs 2021）：
        # **4 位纯数字是首位字母被读成数字**（`Z453` 读成 `7453`）→ 要
        # **替换**首位，不能拼到前面。拼接会得到 `Z7453`（5 字符），
        # 而种次号标准形状是「1 字母 + 3 位数字」，多一位整本错位
        # （Z450 / Z7453 / Z455A 的排序直接乱掉）。
        # 替换字母用 head_hint（本格已读出的首字母众数），**不用形近表**：
        # `7` 在 DIGIT_AS_LETTER 里是 T，但那一格全是 Z，hint 才是强证据。
        # 2~3 位才是「首位整个丢了」（`57` → `J57`），仍然拼接；
        # 1 位没有信息（`(1)` 掉括号的册次），不猜。
        if len(tok) == 4:
            cand = head_hint + tok[1:]
        elif len(tok) < 2:
            return None
        else:
            cand = head_hint + tok
        return cand if CUTTER_RE.match(cand) else None
    if len(tok) < 3 or CUTTER_RE.match(tok):
        return None                                   # 已经合法 / 太短，不猜

    body, sep, aux = tok.partition("-")               # 辅助号原样带着，不参与猜
    if len(body) < 3:
        return None

    head, rest = body[0], body[1:]
    if head.isdigit():
        letters = DIGIT_AS_LETTER.get(head, "")
        if not letters:
            return None
        # 主人 2026-11-07：「猜不准也得蒙一个上去」。
        # 先按实测频率挑（0→D、1→L，见 DIGIT_TO_HEAD），挑中主类字母才退回避选。
        pick = DIGIT_TO_HEAD.get(head) or letters[0]
        if pick == main_class or pick not in letters:
            pick = ([c for c in letters if c != main_class] or list(letters))[0]
        head = pick
    elif not (head.isalpha() and head.isascii()):
        return None
    if head == main_class:                            # 主类字母开头的是分类号，不是种次号
        return None

    last = rest[-1]
    middle = rest[:-1]
    if not middle:
        return None                                   # 只剩一位，没有可猜的数字位

    out = []
    for ch in middle:
        if ch.isdigit():
            out.append(ch)
        elif ch in LETTER_AS_DIGIT:
            out.append(LETTER_AS_DIGIT[ch])
        else:
            return None                               # 汉字 / 符号 → 根本不是号

    if last.isdigit():
        out.append(last)
    elif last in _TAIL_LETTERS:
        out.append(last)                              # 真当过尾字母，保留
    elif last in LETTER_AS_DIGIT:
        out.append(LETTER_AS_DIGIT[last])             # O/I/S… 更像数字
    elif last.isalpha() and last.isascii():
        out.append(last)                              # 不在形近表里的字母，只能是字母
    else:
        return None

    cand = head + "".join(out) + (f"-{aux}" if sep else "")
    return cand if CUTTER_RE.match(cand) else None


@dataclass
class Tok:
    """一本书里读到的一段文字（裁剪图坐标系）。"""
    text: str
    score: float
    h: float
    """字高（像素）。书名通常比索书号印得大 —— 挑书名就靠它。"""


@dataclass
class Parsed:
    cls: str | None = None
    cls_conf: float | None = None
    cutter: str | None = None
    cutter_conf: float | None = None
    volume: str | None = None
    """卷次原文，如 `(27)`、`(1)1`。和 cls/cutter 一样是**读到的原文**，不做解释。"""
    title: str | None = None
    others: tuple[str, ...] = ()
    cutter_guessed_from: str | None = None
    """这个种次号是**猜出来的**时，填修复前的原文（如 `JOOOL`）；真读到的为 None。

    有了它，界面才能把"猜的号"标成待确认而不是正确。**这个字段只影响展示与标记，
    不影响对账** —— 猜的号照样参与对账（主人 2026-11-07：错了也比空着好）。"""

    @property
    def call_no(self) -> str | None:
        if not (self.cls and self.cutter):
            return None
        return f"{self.cls}/{self.cutter}" + (f" {self.volume}" if self.volume else "")


def parse(tokens: list[Tok], main_class: str,
          head_hint: str | None = None) -> Parsed:
    """从一本书的文字里挑出分类号、种次号、卷次、书名。挑不到就留空。"""
    cls_pick: tuple[float, str, float] | None = None      # (排序键, 号, 置信度)
    cut_pick: tuple[float, str, float, str | None] | None = None
    cls_cands: list[tuple[float, str, float]] = []        # 所有「类号形状」的块
    volume: str | None = None
    volume_score = 0.0
    others: list[str] = []
    title_by_text: dict[str, float] = {}

    for t in tokens:
        raw = normalize(t.text)
        if VOLUME_RE.match(raw):
            # ★ 卷次这一行不许再往下当分类号/种次号解析。
            # 2026-11-08：原来是 `and t.score >= volume_score` 才 continue，
            # 于是「同一本册次被读成多块、分数不齐」时（现场 1927 是
            # 0.999/0.999/0.998），低分那块漏下去 → strip 成 `1` → 补成 `H1`。
            # 现在匹配就 continue，分数只用来决定「哪一块当 volume」。
            if t.score > volume_score:
                volume, volume_score = raw, t.score
            continue
        for part in split_tokens([t.text]):
            # ★ 纯数字书次号（3~4 位）**优先**：馆藏的 `081`/`052`/`2435`/`7203`
            # 是这种取号法（四角号码/流水号）的原样号。必须排在 as_class /
            # as_cutter 前面 —— 否则 as_cutter 会把 `2435` 猜成 `Z435`、
            # `052` 直接丢掉（实测）。
            # 3 位、或首位是 0 的 4 位（`0277`/`0595`，0 蒙不出唯一字母）
            # 才按原样收；`2435`/`7203` 这种 4 位仍交给 repair —— 现场实测
            # `Z775` 会被读成 `2775`，必须能补回 Z（基线 1处理.jpg 守住）。
            if part.isdigit() and (len(part) == 3 or (len(part) == 4 and part[0] == "0")):
                key = t.score - 95.0
                if cut_pick is None or key > cut_pick[0]:
                    cut_pick = (key, part, t.score, part)
                continue
            c = as_class(part, main_class)
            if c is not None:
                # 分类号优先取「带小数点的完整形」（J657.32 比 J657 可信），再比分数
                key = t.score + (0.15 if "." in c else 0.0)
                cls_cands.append((key, c, t.score))
                continue
            u = as_cutter(part, main_class)
            if u is not None:
                if cut_pick is None or t.score > cut_pick[0]:
                    cut_pick = (t.score, u, t.score, None)
                continue
            # 真读不出形状，但可能只是「数字位被读成字母」（JOOOL 应为 J000L）。
            # 猜一个回来 —— 但**永远排在真实读数后面**（键减 100），
            # 同一本书里只要有一块读得合法，就不会用猜的顶掉它。
            g = repair_cutter_digits(part, main_class, head_hint)
            if g is not None:
                key = t.score - 100.0
                if cut_pick is None or key > cut_pick[0]:
                    cut_pick = (key, g, t.score, part)
                continue
            if len(part) >= 2 and not part.isdigit():
                others.append(t.text)
                title_by_text[t.text] = max(title_by_text.get(t.text, 0.0), t.h * t.score)

    # 分类号：在候选里挑一个（带小数点的优先、分数高的优先）。
    # ★ 2026-11-08：剩下的候选若也是合法种次号形状，就拿来当种次号 ——
    # 一本书里出现两个「类号形状」的块时，第二块往往是**首字母与主类相同的
    # 著者号**（馆藏 `B086/B168`、`B5/B403`、`C52/C074A`，共 219 条）。
    # 之前它被当成「第二个类号」直接丢弃，整本就没有种次号。
    if cls_cands:
        cls_cands.sort(key=lambda x: x[0], reverse=True)
        cls_pick = cls_cands[0]
        seen_cls = {cls_pick[1]}          # 同一个串重复出现时不能自己当自己的种次号
        for _, c, score in cls_cands[1:]:
            if c in seen_cls:
                continue
            seen_cls.add(c)
            if len(c) >= 4 and CUTTER_RE.match(c) \
                    and (cut_pick is None or score > cut_pick[0]):
                cut_pick = (score, c, score, None)

    # 书名：不在号里的文字里，字高最大的那一条（书名印得最大）
    title = None
    if title_by_text:
        title = normalize(max(title_by_text, key=lambda k: title_by_text[k]))[:40] or None

    return Parsed(
        cls=cls_pick[1] if cls_pick else None,
        cls_conf=cls_pick[2] if cls_pick else None,
        cutter=cut_pick[1] if cut_pick else None,
        cutter_conf=cut_pick[2] if cut_pick else None,
        volume=volume,
        title=title,
        others=tuple(dict.fromkeys(others)),
        cutter_guessed_from=cut_pick[3] if cut_pick else None,
    )
