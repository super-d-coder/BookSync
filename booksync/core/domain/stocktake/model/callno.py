# -*- coding: utf-8 -*-
"""索书号的**排序比较**（纯函数，不碰 IO、不碰库）。

为什么单独写一个：图纸上"这一格从 `I247.57 Z873B` 到 `I247.57 Z905`"是一个**区间**，
要知道某个号落不落在里面，就得会正确地比大小。项目里已经有两个 `sort_key`
（`correct.py` 和 `report.py`），都是拿 `int()` 比类号 —— 实测在真值序列上
报 3 处违例，其中 2 处是误报。**不能照抄，也不许再写第二套口径。**

中图法分类号是**层次十进制**，不是整数：

    I247.5  <  I247.57  <  I247.6        （不是 "2475" < "24757" 那种字符串比）

所以分类号里的数字要按 `Decimal` 比，不能按字符串、也不能按 int。

卷次（`(27)`、`(1)1`）**不参与排序** —— 它只用于展示和找书，
把它算进去会让同一套书的每一卷被当成不同的"种"（`docs/refactor/02` 有这条）。
"""
import re
from decimal import Decimal, InvalidOperation
from typing import Tuple

_CLS = re.compile(r"^([A-Z]+)\s*(\d+(?:\.\d+)?)\s*(.*)$")
_CUT = re.compile(r"^([A-Z]+)\s*(\d+)\s*(.*)$")
_VOL = re.compile(r"\s*[（(]\s*\d+\s*[)）]\s*\d*\s*$")


def strip_volume(call_no: str) -> str:
    """去掉尾部的卷次：`I247.58/F425A (27)` → `I247.58/F425A`。"""
    return _VOL.sub("", str(call_no or "").strip())


def split_parts(call_no: str) -> Tuple[str, str]:
    """拆成（分类号, 种次号）。分隔符 `/` 或空格都认 —— 馆方表里写空格，引擎输出写斜杠。

    没有种次号时返回 `(分类号, '')`，比如只读到 `I247.59` 的残号。
    """
    t = strip_volume(call_no).upper().replace("／", "/")
    if "/" in t:
        cls, _, cut = t.partition("/")
        return cls.strip(), cut.strip()
    # 没有斜杠：在"字母数字 空格 字母"交界处切，如 `I247.58 F425A`
    m = re.match(r"^([A-Z]+\d+(?:\.\d+)?(?:-[0-9A-Z]+)?)\s+([A-Z].*)$", t)
    if m:
        return m.group(1), m.group(2)
    return t, ""


def cls_key(cls: str) -> tuple:
    """分类号的比较键：`I247.57` → ('I', (2,4,7,10,5,7), '')。

    ★ 2026-11-07 **从 Decimal 改成逐位**。这是"分类判断出错"的核心。

    中图法类号是**层次十进制**：`A7` → `A76` → `A762`，每一位是下一层。
    用 `Decimal('762')` 和 `Decimal('81')` 比，762 > 81，于是把 **A762 判成排在 A81 之后**
    —— 但 A762 属 A7、A81 属 A8，**A7 本来就在 A8 前面**。实测全表 202 格因此被误判
    "首尾反了"（`1A-3-2: A762 L309 ~ A81 B512` 就是其中一个）。

    逐位比较：数字按位拆成元组，`.` 记作 10（比任何数字都大，表示"整位结束、进小数"）。

        A762    → (7, 6, 2)
        A81     → (8, 1)          → 7 < 8，A762 在前 ✓
        I247.5  → (2,4,7,10,5)
        I247.57 → (2,4,7,10,5,7)  → 短的小，247.5 < 247.57 ✓
        I247.6  → (2,4,7,10,6)    → 第 5 位 5 < 6 ✓

    尾部的辅助号（`-53`、`-2`）原样带上，排在数字之后。
    """
    m = _CLS.match(str(cls or "").strip().upper())
    if not m:
        return (str(cls or ""),)          # 认不出来就按字符串比，至少稳定
    letters, num, rest = m.groups()
    digits = tuple(int(c) if c.isdigit() else 10 for c in num)
    return (letters, digits, rest.strip())


def cutter_key(cut: str) -> tuple:
    """种次号的比较键：`Z318` → ('Z', 318, '')；`F425A` → ('F', 425, 'A')。

    字母前缀整体比（`JB22-2` 的 `JB` 是一个前缀，不是 `J` + `B`），
    数字按整数，剩下的后缀（字母 / `-2`）按字符串。
    """
    m = _CUT.match(str(cut or "").strip().upper())
    if not m:
        return (str(cut or ""),)          # 残号 / 乱码：按字符串，稳定但不保证有意义
    letters, num, rest = m.groups()
    return (letters, int(num), rest.strip())


def call_key(call_no: str) -> tuple:
    """整串的比较键。**卷次不参与**（同一套书的不同卷在这里相等）。

    返回四元组，方便直接拿去排序：
        (分类号键, 种次号键, 有没有种次号, 规范化原文)

    第四项用**规范化后**的串（`I247.57/Z905`），不是用户写的原样 ——
    否则 `I247.57 Z905`（馆方表的写法）和 `I247.57/Z905`（引擎的写法）
    会得到两个不相等的键，区间判断当场失效（这条是被测试抓出来的）。
    第三项把"只有分类号的残号"排在同分类号前面（残号信息更少，不该插到中间）。
    """
    raw = str(call_no or "").strip()
    cls, cut = split_parts(raw)
    return (cls_key(cls), cutter_key(cut), 0 if cut else 1, f"{cls}/{cut}" if cut else cls)


def in_range(call_no: str, lo: str, hi: str) -> bool:
    """这个号落不落在 [lo, hi] 里（闭区间）。

    任意一端为空或全是 `-`（馆方表里第 1 层写 `------`）→ **返回 False**。
    那不是"这一端不限"，是"这一格没登记"。2026-11-05 的教训：
    把一端为空当成"不限"，会让一个尾号错成 `I2475.` 的格（馆方把小数点丢了）
    吃下全馆的号，六个格全部推错、且推成同一个。
    """
    def usable(x: str) -> bool:
        s = str(x or "").strip()
        return bool(s) and set(s) != {"-"}

    if not (usable(lo) and usable(hi)):
        return False
    k = call_key(call_no)
    return call_key(lo) <= k <= call_key(hi)
