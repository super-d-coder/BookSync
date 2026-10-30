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

CLASS_RE = re.compile(r"^[A-Z]{1,3}\d{1,3}(?:\.\d{1,3})?(?:-\d{1,3})?$")
CUTTER_RE = re.compile(r"^[A-Z]\d{1,4}[A-Z]?(?:-\d{1,3})?$")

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
        pat = re.compile(rf"^{re.escape(main_class)}\d{{1,3}}(?:\.\d{{1,3}})?(?:-\d{{1,3}})?$")
        _CLASS_CACHE[main_class] = pat
    return pat

# OCR 把首字母读成数字。只允许「主类字母与首数字是实测形近对」才替换：
# I↔1、O↔0、J 与 7 不是形近 —— 拿 J 去替换 705-3 在 J 基线上是灾难（历史教训）。
DIGIT_AS_LETTER = {"1": "IL", "0": "OD", "2": "Z", "5": "S", "8": "B"}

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
    if first.isdigit() and main_class in DIGIT_AS_LETTER.get(first, ""):
        patched = main_class + tok[1:]
        if strict.match(patched):
            return patched
    # 逗号当成小数点：J657,32
    if tok.startswith(main_class):
        patched = tok.replace(",", ".")
        if strict.match(patched):
            return patched
    return None


def as_cutter(tok: str, main_class: str) -> str | None:
    if not tok or tok.startswith(main_class):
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
    patched = tok.replace(",", "")
    if CUTTER_RE.match(patched):
        return patched
    return None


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

    @property
    def call_no(self) -> str | None:
        if not (self.cls and self.cutter):
            return None
        return f"{self.cls}/{self.cutter}" + (f" {self.volume}" if self.volume else "")


def parse(tokens: list[Tok], main_class: str) -> Parsed:
    """从一本书的文字里挑出分类号、种次号、卷次、书名。挑不到就留空。"""
    cls_pick: tuple[float, str, float] | None = None      # (排序键, 号, 置信度)
    cut_pick: tuple[float, str, float] | None = None
    volume: str | None = None
    volume_score = 0.0
    others: list[str] = []
    title_by_text: dict[str, float] = {}

    for t in tokens:
        raw = normalize(t.text)
        if VOLUME_RE.match(raw) and t.score >= volume_score:
            volume, volume_score = raw, t.score
            continue          # ★ 卷次这一行不许再往下当分类号/种次号解析
        for part in split_tokens([t.text]):
            c = as_class(part, main_class)
            if c is not None:
                # 分类号优先取「带小数点的完整形」（J657.32 比 J657 可信），再比分数
                key = t.score + (0.15 if "." in c else 0.0)
                if cls_pick is None or key > cls_pick[0]:
                    cls_pick = (key, c, t.score)
                continue
            u = as_cutter(part, main_class)
            if u is not None:
                if cut_pick is None or t.score > cut_pick[0]:
                    cut_pick = (t.score, u, t.score)
                continue
            if len(part) >= 2 and not part.isdigit():
                others.append(t.text)
                title_by_text[t.text] = max(title_by_text.get(t.text, 0.0), t.h * t.score)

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
    )
