# -*- coding: utf-8 -*-
"""只解层板上的码。不 import paddle、不加载任何模型。

为什么单独一个文件
------------------
提交链路要求"上传后 1 秒内告诉馆员这张图能不能用"。而识别引擎光是 import +
加载模型就要 6 秒。两者混在一起，早晚有人 import 错，然后一次上传从 0.4 秒变成 8 秒。
**物理隔离比注释可靠。**

为什么要分带扫
--------------
整图直接解码会漏 —— 条码相对整图太小。实测 `1处理.jpg`（4470×2430）整图返回空，
按高度切成 7 条窄带后立刻读到 `34B-5-2`。所以这里是分带扫，
每带原样一次、Otsu 二值化再一次（高压缩 JPEG 会把条码细节压坏，二值化能救回来）。
"""
from typing import List, Tuple

import cv2
import numpy as np

from ...domain.stocktake.model.valobj import BarcodeHit

N_STRIP = 7
"""分带数。7 条时每条约 350px 高，条码在这个尺度上能被稳定检出。"""


def _decode(im, y0: int, out: List[BarcodeHit], seen: set) -> None:
    try:
        import zxingcpp
    except ImportError:
        return
    for r in zxingcpp.read_barcodes(im):
        text = (r.text or "").strip()
        if not text or text in seen:
            continue
        po = r.position
        xs = [po.top_left.x, po.top_right.x, po.bottom_left.x, po.bottom_right.x]
        ys = [po.top_left.y, po.top_right.y, po.bottom_left.y, po.bottom_right.y]
        seen.add(text)
        out.append(BarcodeHit(
            text=text,
            width=float(max(xs) - min(xs)),
            x=float((max(xs) + min(xs)) / 2),
            y=float(y0 + (max(ys) + min(ys)) / 2),
        ))


class ZxingBarcodeReader:
    """IBarcodeReaderPort 的实现。无状态，可复用。"""

    def __init__(self, n_strip: int = N_STRIP, enhance: bool = True):
        self.n_strip = n_strip
        self.enhance = enhance

    def read(self, image: bytes) -> Tuple[BarcodeHit, ...]:
        buf = np.frombuffer(image, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            return ()

        out: List[BarcodeHit] = []
        seen: set = set()
        H = img.shape[0]
        step = max(1, H // self.n_strip)

        for i in range(self.n_strip):
            y0 = max(0, i * step - step // 2)
            y1 = min(H, (i + 1) * step + step // 2)
            strip = img[y0:y1, :]

            before = len(out)
            _decode(strip, y0, out, seen)
            if self.enhance and len(out) == before:
                # 只在原样没读到时才做二值化 —— 省时间，也避免二值化引入假码
                grey = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
                _, bw = cv2.threshold(grey, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                _decode(cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR), y0, out, seen)

        out.sort(key=lambda h: h.y)
        return tuple(out)
