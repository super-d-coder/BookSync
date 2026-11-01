# -*- coding: utf-8 -*-
"""书脊分割识别器 —— `IRecognizerPort` 的第二个实现。

链路：**分割每一本 → 按 mask 立正 → 擦掉邻居 → 转 90° 摆平 → 逐本 OCR → 解析形状**

和现役引擎（`engine/`，整带直读）的区别只有一句：
    旧的是「先找带、再沿 x 分段、靠 x 靠近来猜某段文字属于哪本」；
    新的是「先确定这是哪一本，再读它」。
后者的归属是**结构性的**（读的就是这本书自己的像素），不是靠坐标容差猜的 ——
复本多、书挤、斜拍的时候，这个差别就是"种次号挂到邻居身上"和"不会挂错"的差别。

边界（严格按架构）：
    · 只输出 `RecognizedCell` —— 读了什么、读全没读全；
    · **不判断对错、不拿馆方库比对、不做整面单调性纠错**，那些是业务层的事；
    · 读不出来就是 None，不猜。

已知取舍：
    · 慢在哪：每本一次 OCR（批量提交），一张图 ~5~10s；
    · 分割漏掉的书**不会出现在结果里**（和旧引擎一样）。要发现它，得靠业务层
      用"馆方种数 / mask 数 / 上一轮读数"做交叉校验，不是识别模块的职责。
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from ....domain.stocktake.model.valobj import RecognizedBook, RecognizedCell, SeenText
from . import parse as P
from . import read as R
from . import rectify as X
from .seg import SpineSegmenter

# 书标在书脊上的位置：贴着书脊下沿。0.62~1.0 覆盖实测的全部构图
# （25A 系列标签在 0.74~0.93，34B 在 0.75~0.93）。
LABEL_BAND = (0.62, 1.00)
TITLE_BAND = (0.00, 0.58)
LABEL_MIN_SIDE = 1200     # 书标带：字高靠这个撑起来
LABEL_MAX_SIDE = 2600
TITLE_MIN_SIDE = 640      # 书名本来字就大，不用放大太多（省一半时间）
TITLE_MAX_SIDE = 1500


def _decode(image: bytes) -> np.ndarray | None:
    buf = np.frombuffer(image, dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


class SpineRecognizer:
    """IRecognizerPort 的实现（分割 + 逐本直读）。"""

    def __init__(self, data_dir: Path, model_path: Path | str,
                 imgsz: int = 1024, conf: float = 0.25):
        self.data_dir = Path(data_dir)
        self.model_path = Path(model_path)
        # 启动时就确认模型在，别等到第一张图上到后台线程才炸 ——
        # 那时候报错藏在 worker 日志里，界面只看到"识别失败"，没人知道是没模型。
        if not self.model_path.exists():
            raise FileNotFoundError(
                f"分割模型不存在：{self.model_path}\n"
                "导出一次即可（见 spine/seg.py 文件头）：\n"
                "  YOLO('best_senior.pt').export(format='onnx', imgsz=1024, "
                "opset=12, simplify=False)\n"
                "或用 BOOKSYNC_SPINE_ONNX 指向已有的 onnx。")
        self._seg: Optional[SpineSegmenter] = None
        self._imgsz = imgsz
        self._conf = conf

    # ── 端口 ────────────────────────────────────────────────

    def recognize(self, image: bytes, main_class: str = "J") -> RecognizedCell:
        t0 = time.time()
        bgr = _decode(image)
        if bgr is None:
            raise ValueError("图片解不开（不是有效的 jpg/png）")

        seg = self._segmenter()
        spines = seg(bgr)

        # ── 第一趟：书标带，专门读索书号 ──
        # 为什么不整条书脊一次读完：整条读完要把 2100px 压进 2400px 的长边，
        # 小小的书标（只占书脊下 1/3）被压成 40px 字高，检测直接漏掉 ——
        # 实测 1处理.jpg 有 7 本就因此"书名读到了、索书号一个没读到"。
        label_crops = [self._crop(sp, bgr, LABEL_BAND, LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                       for sp in spines]
        valid = [(i, c) for i, c in enumerate(label_crops) if c is not None]
        pages = R.read([c for _, c in valid])
        tok_map = {i: pages[k] for k, (i, _) in enumerate(valid)}

        parsed = []
        retry_idx, retry_crops = [], []
        for i, sp in enumerate(spines):
            toks = tok_map.get(i, [])
            p = P.parse(toks, main_class)
            parsed.append((p, toks))
            if not (p.cls and p.cutter):       # 没读全的，把带往上挪一点再读一次
                c2 = self._crop(sp, bgr, (0.50, 0.92), LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                if c2 is not None:
                    retry_idx.append(i)
                    retry_crops.append(c2)

        for i, toks in zip(retry_idx, R.read(retry_crops)):
            p_old, toks_old = parsed[i]
            p_new = P.parse(toks, main_class)
            parsed[i] = (P.Parsed(          # 只补缺的那一半，已读到的不被覆盖
                cls=p_old.cls or p_new.cls,
                cls_conf=p_old.cls_conf if p_old.cls else p_new.cls_conf,
                cutter=p_old.cutter or p_new.cutter,
                cutter_conf=p_old.cutter_conf if p_old.cutter else p_new.cutter_conf,
                volume=p_old.volume or p_new.volume,
                title=p_old.title or p_new.title,
                others=tuple(dict.fromkeys(p_old.others + p_new.others)),
            ), toks_old + toks)

        # ── 还没读全的，最后来一趟 CLAHE 增强（浅色书脊上的白标签靠它）──
        still = [i for i, (p, _) in enumerate(parsed) if not (p.cls and p.cutter)]
        if still:
            clahe_crops = []
            for i in still:
                c = self._crop(spines[i], bgr, LABEL_BAND, LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                if c is not None:
                    clahe_crops.append(R.clahe(c))
            for i, toks in zip(still, R.read(clahe_crops)):
                p_old, toks_old = parsed[i]
                p_new = P.parse(toks, main_class)
                parsed[i] = (P.Parsed(
                    cls=p_old.cls or p_new.cls,
                    cls_conf=p_old.cls_conf if p_old.cls else p_new.cls_conf,
                    cutter=p_old.cutter or p_new.cutter,
                    cutter_conf=p_old.cutter_conf if p_old.cutter else p_new.cutter_conf,
                    volume=p_old.volume or p_new.volume,
                title=p_old.title or p_new.title,
                    others=tuple(dict.fromkeys(p_old.others + p_new.others)),
                ), toks_old + toks)

        # ── 第二趟：书脊上部，专门读书名（低分辨率，只为"人核对时有线索"）──
        title_crops = [self._crop(sp, bgr, TITLE_BAND, TITLE_MIN_SIDE, TITLE_MAX_SIDE)
                       for sp in spines]
        valid_t = [(i, c) for i, c in enumerate(title_crops) if c is not None]
        tpages = R.read([c for _, c in valid_t])
        titles = {i: p for (i, _), p in zip(valid_t, tpages)} if valid_t else {}

        books = tuple(
            self._to_book(sp, p, toks, titles.get(i, []))
            for i, (sp, (p, toks)) in enumerate(zip(spines, parsed)))
        books = self._drop_slivers(books, spines)
        code, bpx = self._cell_code(image)

        return RecognizedCell(
            cell_code=code,
            barcode_px=bpx,
            books=books,
            orphans=(),                       # 逐本裁图，不存在"归不到书"的文字
            elapsed_ms=int((time.time() - t0) * 1000),
        )

    # ── 内部 ────────────────────────────────────────────────

    def _segmenter(self) -> SpineSegmenter:
        if self._seg is None:
            self._seg = SpineSegmenter(self.model_path, imgsz=self._imgsz, conf=self._conf)
        return self._seg

    @staticmethod
    def _crop(sp, bgr: np.ndarray, band: tuple[float, float],
              min_side: int, max_side: int) -> np.ndarray | None:
        up = X.upright(bgr, sp.quad, sp.mask)
        if up.img.shape[0] < 40 or up.img.shape[1] < 12:
            return None
        patch = X.band(up, band[0], band[1])
        flat = X.lay_flat(patch, ccw=True)     # 实测：CW 会把 1247.58 读成 425/24758
        return X.upscale(flat, min_side=min_side, max_side=max_side)

    @staticmethod
    def _drop_slivers(books: tuple[RecognizedBook, ...],
                      spines: list) -> tuple[RecognizedBook, ...]:
        """丢掉画面边缘那种"窄条假框"。

        分割在图像边界上偶尔会给出一个只有 20~30px 宽的细条（实测 25A-3-2
        最左边那个，宽 26px，而同图真书 65px）。它读不出任何字，会变成
        复核页里一行"有书但什么都没有"的幽灵记录。

        判据要**两个条件同时成立**才丢：宽度不到同图中位数的一半，
        且**既没有索书号也没有书名**。真书再窄也会读到点东西（书名总有）。
        """
        if not books or not spines:
            return books
        widths = sorted(s.width_px for s in spines)
        med = widths[len(widths) // 2]
        keep = [b for b, s in zip(books, spines)
                if not (s.width_px < 0.5 * med and not b.call_no and not b.title)]
        return tuple(keep)

    @staticmethod
    def _pick_title(toks: list[P.Tok]) -> str | None:
        """书名：书脊上部字最大的那条（书名比作者/出版社印得大）。
        只做"给个线索"，不追求准 —— 准不了，书脊上还印着系列名和作者。"""
        cands = [t for t in toks
                 if len(P.normalize(t.text)) >= 2 and any("\u4e00" <= c <= "\u9fff"
                                                          for c in t.text)]
        if not cands:
            return None
        best = max(cands, key=lambda t: t.h * max(t.score, 0.1))
        return P.normalize(best.text)[:40] or None

    def _to_book(self, sp, p: P.Parsed, toks: list[P.Tok],
                 title_toks: list[P.Tok]) -> RecognizedBook:
        frags = tuple(SeenText(x=float(sp.x), text=t.text, score=float(t.score))
                      for t in toks)
        return RecognizedBook(
            x=float(sp.x),
            # 不用 `p.call_no`：那个带卷次（`I247.58/F425A (27)`），而下游的
            # `call_no` 是**对账号**（馆方清单入库时已去册次）。卷次单独走
            # `volume`，两件事别混在一根字符串里 —— 混了以后 suggest 的编辑距离
            # 会因为多出 ` (27)` 永远差 4 个字符，候选一条都出不来。
            call_no=(f"{p.cls}/{p.cutter}" if (p.cls and p.cutter) else None),
            cls=p.cls,
            cutter=p.cutter,
            cls_conf=p.cls_conf,
            cutter_conf=p.cutter_conf,
            volume=p.volume,
            title=self._pick_title(title_toks) or p.title,
            fragments=frags,
            alternatives=(),
            # 这本书的 **mask 轮廓**（原图像素，沿书脊真实边缘的多边形）——
            # 复核页拿它画"就是这一本"，比外接矩形贴合，斜放的书也对。
            outline=tuple((float(px), float(py)) for px, py in sp.outline),
        )

    @staticmethod
    def _cell_code(image: bytes):
        """层板条码。用现成的条码端口，不加载任何模型（亚秒级）。"""
        try:
            from ..barcode import ZxingBarcodeReader
            hits = ZxingBarcodeReader().read(image)
        except Exception:                      # noqa: BLE001
            return None, None
        codes = [h for h in hits if len(h.text) >= 6 and "-" in h.text]
        if not codes:
            return None, None
        last = max(codes, key=lambda h: h.y)   # 格位码在本格下方那块层板上
        return last.text, int(round(last.width))


def model_fingerprint(path: Path) -> str:
    """模型指纹。换过模型时缓存的扫描结果必须失效（引擎侧没有状态，靠这个比）。"""
    p = Path(path)
    if not p.exists():
        return "missing"
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]
