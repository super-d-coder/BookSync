# -*- coding: utf-8 -*-
"""认出"不是书、也什么都没读到"的读数 —— **只用于展示过滤，不删任何数据**。

背景（2026-11-09）：分割在密集书脊上偶尔会给出一个细长的假框（画面边缘、
书立、缝隙）。`spine._drop_slivers` 会丢掉最窄的那批（< 15px），但 20~40px
的那种会留在库里 —— 它没有分类号、没有种次号、没有书名、一个字的原文都没有，
在复核页上就是一行"有书但什么都没有"的幽灵，人既看不懂也删不掉
（`source='ocr'` 按铁律不许删）。

主人 2026-11-09 定的口径：
> "无号无字的读数如果变成不是书，建议前端就不要展示了，直接不放出来，
>  这个给它静默去掉，相当于直接丢弃，但是数据库有记录。"

所以这里的 `is_noise()` **只决定"给不给人看"**：
  · 数据仍在 `observations` 里，随时能捞出来审计；
  · 本数统计要跟展示一致（否则界面 34 本、统计 38 本，数字对不上）。

判据四条同时成立才算噪声（缺一条都不算）：
  1. `source='ocr'`（人补录的永远不隐藏）；
  2. 分类号、种次号、书名、读到的原文（`fragments`）**四样全空**；
  3. 有轮廓，且**上边长 < 40px**；
  4. 没有人给它下过处置（改号 / 标读不出 …）—— 人碰过就说明它可能是本书。

为什么阈值是 40px、为什么量"上边长"：
  · 实测 25A-6-2（scan 77）左边那 4 本真书，上边长 52~107px；
    而历史上那个假框（25A-3-2 最左，注释里记的）宽 26px；
  · **不能量包围盒宽**：书脊是斜的，包围盒的最右点可能在书顶、最左点在书底，
    同一本 107px 的书量出 357px（详见 review.html `synthOutline` 的注释）。
"""
import math
from typing import Optional, Sequence, Tuple

NOISE_MAX_WIDTH = 40.0
"""上边长小于这个值、又一个字都没读到的，判为噪声（不进界面、不进本数）。"""


def top_edge_len(outline: Optional[Sequence[Sequence[float]]]) -> float:
    """轮廓的"上边长"：包围盒左上角 / 右上角**最近的那两个点**之间的距离。

    没有轮廓（老数据 / `real` 引擎）返回一个大数 —— 宁可显示，不误藏。
    """
    pts = [tuple(p) for p in (outline or ()) if len(p) >= 2]
    if len(pts) < 3:
        return 1e9
    x0 = min(p[0] for p in pts)
    x1 = max(p[0] for p in pts)
    y0 = min(p[1] for p in pts)

    def near(cx: float, cy: float) -> Tuple[float, float]:
        return min(pts, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)

    tl, tr = near(x0, y0), near(x1, y0)
    return math.hypot(tr[0] - tl[0], tr[1] - tl[1])


def is_noise(obs, handled: bool = False) -> bool:
    """这条读数是不是"不是书"的噪声（只影响展示，不影响数据）。

    `handled=True`：人给它下过处置（改号 / 标「读不出」/ 标错架 …）。
    碰过就不藏 —— 那说明人认为那里真的有本书。
    """
    if handled:
        return False
    if getattr(obs, "source", "ocr") != "ocr":
        return False
    if obs.cls_raw or obs.cutter_raw or obs.title_raw or obs.fragments:
        return False
    return top_edge_len(obs.outline) < NOISE_MAX_WIDTH
