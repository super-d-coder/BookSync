# -*- coding: utf-8 -*-
"""自动定位两条带 —— 不用手工量 y。

【为什么能自动】
书是**立在层板上**的，所以「一格」就是上下两条层板之间的空间。
而层板是照片里最好找的东西：它**又亮、又平**（没有书脊那些竖线纹理）。
实测 1.jpg 上层板得分 4.25、下层板 3.78，而其它候选只有 0.5~1.5 —— 信号非常干净。

【额外的强约束】
格位码（如 34B-5-2）就**贴在层板上**，所以「离条码最近的那条候选」几乎必然是真层板。
实测：1.jpg 下层板 y=2554、条码中心 y=2607（差 53）；新图 y=2253 / 2316（差 63）。

【比例从哪来】
1.jpg 上手工标定过：格子高 h = 下层板 - 上层板，
书标带 ≈ 上层板 + 0.755h ~ +0.945h，书脊带 ≈ 上层板 ~ +0.755h。
这两个数字是唯一「曾经人工量过」的东西，量一次之后对所有照片通用。
"""
from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np

# 层板到两条带的相对位置（相对格子高度）
LABEL_FROM, LABEL_TO = 0.755, 0.945
SPINE_FROM, SPINE_TO = 0.0, 0.755


@dataclass
class Bands:
    top: int          # 上层板 y
    bottom: int       # 下层板 y
    height: int       # 格子高度
    label: Tuple[int, int]   # 书标带（索书号）
    spine: Tuple[int, int]   # 书脊带（书名）
    source: str       # 靠什么定的：barcode / score

    def __str__(self):
        return (f"上层板 y={self.top} · 下层板 y={self.bottom} · 格子高 {self.height}px"
                f"（依据：{self.source}）\n"
                f"    → 书标带 y={self.label}   书脊带 y={self.spine}")


def _smooth(a, k):
    k = int(k) | 1                      # 必须是奇数
    return cv2.GaussianBlur(a.reshape(-1, 1), (1, k), 0).ravel()


def row_profile(img):
    """逐行打分：亮 + 竖边少 + 水平方向平整 = 像层板。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(21, int(g.shape[0] * 0.012))
    bright = _smooth(g.mean(axis=1), k)
    edge = _smooth(np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=1), k)
    flat = _smooth(g.std(axis=1), k)
    z = lambda a: (a - a.mean()) / (a.std() + 1e-6)
    return z(bright) - 0.8 * z(edge) - 0.8 * z(flat)


def find_shelves(img, min_score: float = 0.5) -> List[Tuple[int, float]]:
    """层板候选：分数高于阈值、且彼此间隔不小于图高的 5%。"""
    H = img.shape[0]
    score = row_profile(img)
    gap = max(30, int(H * 0.05))
    picked: List[int] = []
    for i in np.argsort(-score):
        if score[i] < min_score:
            break
        if all(abs(int(i) - p) > gap for p in picked):
            picked.append(int(i))
    picked.sort()
    return [(p, float(score[p])) for p in picked]


def barcode_ys(img) -> List[float]:
    """所有条码的中心 y。条码贴在层板上，因此这是定位层板的最强线索。"""
    try:
        import zxingcpp
    except ImportError:
        return []
    out = []
    for r in zxingcpp.read_barcodes(img):
        po = r.position
        ys = [po.top_left.y, po.top_right.y, po.bottom_left.y, po.bottom_right.y]
        out.append(sum(float(v) for v in ys) / 4.0)
    return out


def _strength(img) -> float:
    """层板信号强度：行投影的「峰 − 均值」。层板水平时这个值明显大。"""
    s = row_profile(img)
    return float(np.percentile(s, 99) - float(np.mean(s)))


def orient(img, verbose: bool = False):
    """把图转成「层板水平」的朝向，返回 (图, 旋转角度)。

    判据是纯粹的几何性质：层板是一条贯穿全宽的平坦亮带，因此只要层板水平，
    行投影就会出现一个突出的峰。两个朝向各算一次，取峰更明显的那个。

    **为什么必须有这一步**：实测 `data/book/2.jpg` 是 3468x4624（竖着拍的），
    不纠正的话整个定位逻辑的前提就错了 —— 它只读出 1 条。
    """
    s0 = _strength(img)
    rot = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    s1 = _strength(rot)
    if s1 > s0 * 1.15:
        if verbose:
            print(f"    图片已转正 90°（层板信号 {s0:.2f} → {s1:.2f}）")
        return rot, 90
    return img, 0


def locate_bands(img, verbose: bool = False) -> Optional[Bands]:
    """返回自动定位出的两条带；定位不出来时返回 None。"""
    H = img.shape[0]
    cands = find_shelves(img)
    if verbose:
        print("    层板候选：" + "  ".join(f"y={y}({s:.2f})" for y, s in cands))
    if not cands:
        return None

    bars = barcode_ys(img)
    near = 0.05 * H

    # 下层板：优先选离条码最近、且足够近的那条候选
    bottom, source = None, "score"
    if bars:
        cand = min(cands, key=lambda c: min(abs(c[0] - b) for b in bars))
        if min(abs(cand[0] - b) for b in bars) <= near:
            bottom, source = cand[0], "barcode"
    if bottom is None:
        bottom = max(cands, key=lambda c: c[1])[0]

    # 上层板：在下层板上方、间隔合理（0.3H~0.95H）的候选里取分数最高的
    ups = [c for c in cands if 0.30 * H <= bottom - c[0] <= 0.95 * H]
    top = max(ups, key=lambda c: c[1])[0] if ups else 0
    if top >= bottom:
        return None

    h = bottom - top
    return Bands(
        top=top, bottom=bottom, height=h,
        label=(round(top + LABEL_FROM * h), round(top + LABEL_TO * h)),
        spine=(round(top + SPINE_FROM * h), round(top + SPINE_TO * h)),
        source=source,
    )
