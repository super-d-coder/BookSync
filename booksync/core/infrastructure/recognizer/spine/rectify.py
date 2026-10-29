# -*- coding: utf-8 -*-
"""把分割出来的四边形「立正」，并擦掉不属于这本书的像素。

为什么必须立正：
    · 相机不可能正对书架，书脊在图上是一个斜的平行四边形；
    · 不立正就只能在**外接矩形**里裁 —— 那正是旧路线 53% 的原因：
      框一歪就切掉自己的首字、带进邻居的字。
    mask 给了真实的四边形，透视变换之后每本书都是一张规矩的竖条。

为什么要把邻居的像素擦掉：
    立正后的四周一定有本书以外的内容（书的厚度、邻居的一角、层板）。
    留着它们，OCR 会把邻居的索书号读进这本书里，而且是**看起来很像真的**那种错。
    所以按 mask 把它们填成书脊自己的平均色。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Upright:
    img: np.ndarray
    """立正后的书脊，(H, W, 3)。H = 长边（书高方向），W = 短边（书脊宽）。"""

    valid: np.ndarray
    """book 的 mask 在立正后的形状 (H, W) bool。用来知道哪块是真书脊。"""

    scale: float
    """立正后 pixels / 原图 pixels。宽高比一致（透视已拉平）。"""


def _corners(quad: np.ndarray) -> np.ndarray:
    """把四个角排成 [左上, 右上, 右下, 左下]。

    按 y 分上下两组、组内按 x 排 —— 书架上的书一定是竖着的（倾角远小于 45°），
    所以这个排法比"绕质心排序再找底边"稳。上一版用绕质心 + 底边最大的边，
    实测在 1处理.jpg 上把长边和短边配错，立正出来是**斜的平行四边形**
    （第 9 本读不到书标就是这个原因）。
    """
    pts = np.asarray(quad, dtype=np.float32).reshape(4, 2)
    by_y = pts[np.argsort(pts[:, 1])]
    top = by_y[:2][np.argsort(by_y[:2, 0])]        # 上排：左, 右
    bot = by_y[2:][np.argsort(by_y[2:, 0])]        # 下排：左, 右
    return np.array([top[0], top[1], bot[1], bot[0]], dtype=np.float32)


def upright(bgr: np.ndarray, quad: np.ndarray, mask: np.ndarray | None = None,
            pad: float = 0.04, pad_long: float = 0.14) -> Upright:
    """按四边形做透视变换，输出竖直书脊。

    pad_long：**沿书高方向**额外扩一圈。模型给出的 mask 常常只盖住书脊中段
    （书顶/书底的白色标签区不在里面），不扩的话书标下半截直接被裁掉。
    横向（书脊宽方向）只扩 pad —— 那边扩多了就是隔壁邻居。
    """
    src = _corners(quad)
    center = src.mean(axis=0)
    # ① 均匀外扩：mask 边界常压在字的边缘上
    src = (src - center) * (1.0 + 2 * pad) + center
    # ② 只沿书高方向再扩（上下各 pad_long）
    if pad_long:
        v = np.array([0.0, 1.0], dtype=np.float32)
        proj = ((src - center) @ v).reshape(-1, 1)
        src = src + v * proj * pad_long

    W = max(2, int(round((np.linalg.norm(src[1] - src[0]) +
                          np.linalg.norm(src[2] - src[3])) / 2)))
    H = max(2, int(round((np.linalg.norm(src[3] - src[0]) +
                          np.linalg.norm(src[2] - src[1])) / 2)))
    if W > H:                              # 躺着的书（少见）：把长短边换回来
        W, H = H, W

    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(bgr, M, (W, H), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)
    valid = np.ones((H, W), bool)
    if mask is not None:
        m8 = (mask.astype(np.uint8) * 255)
        mw = cv2.warpPerspective(m8, M, (W, H), flags=cv2.INTER_NEAREST,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        valid = mw > 0
        if valid.sum() < 0.1 * H * W:      # mask 丢了就退回整块，不要返回空
            valid = np.ones((H, W), bool)
    out = blank_outside(out, valid)
    return Upright(img=out, valid=valid, scale=W / max(1e-6, np.linalg.norm(src[2] - src[3])))


def column_span(valid: np.ndarray, grow: int = 2) -> np.ndarray:
    """把 mask 变成「按列区间贯通的条带」。

    ★ 这是踩过的坑：模型在 4470×2430 的大图上只分割**书脊中段**
    （实测某本 y 502~2176，而书实际 120~2250）。白色书标贴在书脊下沿，
    正好落在 mask 之外 —— 拿原始 mask 擦邻居，会把书标一起擦成平均色，
    结果这本书"读了但什么都没读到"（1处理.jpg 62.5% 的主要失分点）。

    邻居的污染只来自**左右**（书厚、隔壁书脊），上下是书自己的延长线，
    所以这里的有效区按「每一行的 mask 左右沿」贯通到整条高度：
    左右仍然被擦，上下不再被误伤。
    """
    H, W = valid.shape
    rows_with = valid.any(axis=1)
    idx = np.where(rows_with)[0]
    if len(idx) == 0:
        return np.ones((H, W), bool)
    lo = valid.argmax(axis=1).astype(np.float32)
    hi = (W - 1 - valid[:, ::-1].argmax(axis=1)).astype(np.float32)
    all_rows = np.arange(H)
    lo_f = np.interp(all_rows, idx, lo[idx]).astype(int) - grow
    hi_f = np.interp(all_rows, idx, hi[idx]).astype(int) + grow
    out = np.zeros((H, W), bool)
    for r in range(H):
        a, b = max(0, lo_f[r]), min(W - 1, hi_f[r])
        if b >= a:
            out[r, a:b + 1] = True
    return out


def blank_outside(img: np.ndarray, valid: np.ndarray, grow: int = 2) -> np.ndarray:
    """把有效区之外的像素填成书脊的平均色（不是填黑 —— 黑边会被当成笔画）。"""
    if valid.all():
        return img
    span = column_span(valid, grow=grow)
    mean = cv2.mean(img, mask=valid.astype(np.uint8))[:3]
    out = img.copy()
    out[~span] = mean
    return out


def band(up: Upright, y0: float, y1: float) -> np.ndarray:
    """按相对高度切一段。y 是书脊竖向（0=书顶, 1=书底）。"""
    H = up.img.shape[0]
    a, b = int(round(H * y0)), int(round(H * y1))
    a, b = max(0, a), min(H, max(a + 1, b))
    return up.img[a:b]


def lay_flat(patch: np.ndarray, ccw: bool = True) -> np.ndarray:
    """把竖条转成横条，让书标上的字变成水平（PaddleOCR 的原生场景）。"""
    return cv2.rotate(patch, cv2.ROTATE_90_COUNTERCLOCKWISE if ccw else cv2.ROTATE_90_CLOCKWISE)


def upscale(img: np.ndarray, min_side: int = 0, max_side: int = 0) -> np.ndarray:
    """按需缩放。OCR 的输入字高决定成败，实测字高 40~60px 最稳。"""
    h, w = img.shape[:2]
    s = 1.0
    if min_side and min(h, w) < min_side:
        s = min_side / min(h, w)
    if max_side and max(h, w) * s > max_side:
        s = max_side / max(h, w)
    if abs(s - 1.0) < 0.02:
        return img
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))),
                      interpolation=cv2.INTER_CUBIC)
