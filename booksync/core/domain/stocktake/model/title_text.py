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
