# -*- coding: utf-8 -*-
"""OCR 读数层 —— 一批裁好的书脊图进去，一批文字出来。

只做「图 -> 文字块」，不做归属、不做配对：
    每张图就是**一本特定的书**（分割和立正已经保证），所以读到的每一个字
    天然属于这本书。这是新模块相对"整带直读"的结构性优势：
    旧链路要靠 x 坐标的容差去猜"这个 D582 是谁的种次号"，猜错就挂到邻居身上。

批量提交：paddleocr 的 predict 支持一次吃多张，比逐张调用省一个数量级的开销
（旧引擎实测 49 次单独调用 → 1 次批量）。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import cv2
import numpy as np

from .parse import Tok

DET_LIMIT = 4000        # 单张图长边上限；我们自己的裁图已控制在 2400 内

_OCR = None
_OCR_LOCK = threading.Lock()


def get_ocr(det_limit: int = DET_LIMIT):
    """惰性构建 PaddleOCR。参数与现役引擎保持一致（已验证过的组合，别乱改）：

    · enable_mkldnn=False —— Windows + paddle 3.x 的 oneDNN 推理有 bug；
    · use_doc_orientation_classify / use_doc_unwarping=False ——
      文档级预处理会在内部旋转图像，返回的框坐标就和输入图对不上了。
    """
    global _OCR
    if _OCR is not None:
        return _OCR
    with _OCR_LOCK:
        if _OCR is not None:
            return _OCR
        _dll_path()
        from paddleocr import PaddleOCR
        kw = dict(lang="ch", use_textline_orientation=True, enable_mkldnn=False,
                  use_doc_orientation_classify=False, use_doc_unwarping=False)
        try:
            _OCR = PaddleOCR(**kw, text_det_limit_side_len=det_limit,
                             text_det_limit_type="max")
        except TypeError:                       # 老版本没有这两个参数
            _OCR = PaddleOCR(**kw)
        return _OCR


_DLL_DONE = False


def _dll_path() -> None:
    """paddle-gpu 的 pip 版 cudnn/cublas 在 site-packages/nvidia/*/bin，
    而 Windows 的动态加载器只认 PATH（缺这步报 cudnn64_9.dll error 126）。"""
    global _DLL_DONE
    if _DLL_DONE:
        return
    import os
    import site
    import sys
    from pathlib import Path

    cands = []
    for base in site.getsitepackages() + [site.getusersitepackages()]:
        nv = Path(base) / "nvidia"
        if nv.is_dir():
            cands += [str(p) for p in nv.glob("*/bin")]
    if cands:
        os.environ["PATH"] = os.pathsep.join(cands + [os.environ.get("PATH", "")])
    _DLL_DONE = True


def prewarm() -> None:
    """后台预热：paddleocr 的 import + 建模型约 6s，跟读图/分割完全重叠掉。"""
    def _load():
        try:
            get_ocr()
        except Exception:                       # noqa: BLE001
            pass
    threading.Thread(target=_load, daemon=True).start()


@dataclass
class Page:
    """一张裁图读出来的结果。"""
    toks: list[Tok]


def _unpack(page) -> list[Tok]:
    if not isinstance(page, dict):
        try:
            page = dict(page)
        except Exception:                       # noqa: BLE001
            return []
    texts = list(page.get("rec_texts") or [])
    scores = list(page.get("rec_scores") or [])
    polys = list(page.get("rec_polys") or [])
    out: list[Tok] = []
    for i, t in enumerate(texts):
        s = float(scores[i]) if i < len(scores) else 0.0
        h = 0.0
        if i < len(polys):
            try:
                p = np.asarray(polys[i], dtype=np.float32).reshape(-1, 2)
                h = float(p[:, 1].max() - p[:, 1].min())
            except Exception:                   # noqa: BLE001
                h = 0.0
        if str(t).strip():
            out.append(Tok(text=str(t), score=s, h=h))
    return out


def clahe(img: np.ndarray, clip: float = 2.5) -> np.ndarray:
    """局部对比度增强。浅色书脊上的白色标签靠它才出得来（旧引擎 orig+clahe 两路
    里 clahe 那一路就是干这个的）。只在 LAB 的亮度通道上做，不改色相。"""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l2 = cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge([l2, a, b]), cv2.COLOR_LAB2BGR)


def read(images: list[np.ndarray]) -> list[list[Tok]]:
    """批量 OCR。返回与 images 等长的列表，每项是该图的文字块。

    单张失败不影响整批（返回空列表）—— 一本书读不出来是正常结果，
    不能让它把整格拖垮。
    """
    if not images:
        return []
    ocr = get_ocr()
    try:
        pages = list(ocr.predict(images))
    except Exception:                           # noqa: BLE001
        pages = []
        for im in images:                       # 批量失败就退回逐张，别整批丢
            try:
                pages.append(list(ocr.predict(im))[0])
            except Exception:                   # noqa: BLE001
                pages.append({})
    out: list[list[Tok]] = []
    for i in range(len(images)):
        out.append(_unpack(pages[i]) if i < len(pages) else [])
    return out
