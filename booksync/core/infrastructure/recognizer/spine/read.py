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

import os
import sys
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from .parse import Tok

DET_LIMIT = 4000        # 单张图长边上限（GPU）；我们自己的裁图已控制在 2600 内
DET_LIMIT_CPU = 1280
"""CPU 上检测阶段的长边上限。

为什么 CPU 要单独压这一档（2026-11-04 实测，U7 155H）：
检测的耗时**不在模型推理，在 DB 后处理**——同一张 2600×598 的图，
ONNX 原始推理 0.10s，但整条 paddle 检测要 2.0s，其中 1.9s 花在对 2600 宽的
概率图做找轮廓 + 打分（Python/numpy）。
识别阶段仍然从**原图**裁（pipeline 的 CropByPolys 用未缩放输入），
所以压检测分辨率不会让 rec 看到糊图。
实测：上限 4000 → 3.1s/本；1280 → 1.0s/本；960 → 0.78s/本但会把 `J852`
读成 `3852`。1280 是实测能守住读数的最大压缩档。"""

# ── OCR 模型档位 ─────────────────────────────────────────────
# medium = PP-OCRv6_medium（默认，最准）；mobile = PP-OCRv5_mobile。
# 为什么要有这个开关：CPU 上检测一项就吃掉 97% 的时间，实测（2026-11-04，
# U7 155H，书标带 2600×598）medium 17.1s/本、mobile 2.77s/本。
# 没有 N 卡的机器用 medium 一格要 9 分钟，属于不可用；mobile 是唯一能跑的档位。
# 精度代价必须自己复测（1处理.jpg 真值 32 本），不要默认切。
MOBILE = dict(text_detection_model_name="PP-OCRv5_mobile_det",
              text_recognition_model_name="PP-OCRv5_mobile_rec")

_OCR = {}
_OCR_LOCK = threading.Lock()


def default_profile() -> str:
    """没显式指定时按设备选档：GPU 用 medium，CPU 用 mobile。

    环境变量 `BOOKSYNC_OCR_PROFILE=medium|mobile` 可以强制覆盖 ——
    部署到馆方机器时不用改代码就能降档。
    """
    forced = (os.environ.get("BOOKSYNC_OCR_PROFILE") or "").strip().lower()
    if forced in ("medium", "mobile"):
        return forced
    # onnx 后端只跑 CPU（没接 CUDA EP），直接按 CPU 档处理。
    # 更要紧的是**别为了判设备去 import paddle**：没有 N 卡的机器上
    # 一般不会装 paddle，import 失败会被误判成"有卡"，档位回到 medium，
    # 书名趟又跑起来 —— 白白多花一倍时间。实测踩过一次（2026-11-04）。
    if BACKEND == "onnx":
        return "mobile"
    try:
        import paddle
        if paddle.device.get_device().startswith("cpu"):
            return "mobile"
    except Exception:                           # noqa: BLE001
        return "mobile"      # 连 paddle 都没有 = 只能走 onnx = 一定是 CPU
    return "medium"


def default_det_limit(profile: str) -> int:
    """检测长边上限：CPU 降档压到 1280，GPU 保持 4000。

    环境变量 `BOOKSYNC_DET_LIMIT` 可覆盖（现场调参用，不用改代码）。
    """
    forced = (os.environ.get("BOOKSYNC_DET_LIMIT") or "").strip()
    if forced.isdigit():
        return int(forced)
    return DET_LIMIT_CPU if profile == "mobile" else DET_LIMIT


def get_ocr(det_limit: int | None = None, profile: str | None = None):
    """惰性构建 PaddleOCR。参数与现役引擎保持一致（已验证过的组合，别乱改）：

    · enable_mkldnn=False —— Windows + paddle 3.x 的 oneDNN 推理有 bug；
    · use_doc_orientation_classify / use_doc_unwarping=False ——
      文档级预处理会在内部旋转图像，返回的框坐标就和输入图对不上了。

    profile：`medium` / `mobile`，见 `default_profile()`。
    det_limit：检测长边上限，None 时按档位取（见 `default_det_limit`）。
    两者都进缓存键 —— 换了其中任何一个都不该拿到上一个实例。
    """
    profile = profile or default_profile()
    det_limit = det_limit or default_det_limit(profile)
    key = (profile, det_limit)
    got = _OCR.get(key)
    if got is not None:
        return got
    with _OCR_LOCK:
        got = _OCR.get(key)
        if got is not None:
            return got
        _dll_path()
        from paddleocr import PaddleOCR
        kw = dict(lang="ch", use_textline_orientation=True, enable_mkldnn=False,
                  use_doc_orientation_classify=False, use_doc_unwarping=False)
        if profile == "mobile":
            kw.update(MOBILE)
        try:
            ocr = PaddleOCR(**kw, text_det_limit_side_len=det_limit,
                            text_det_limit_type="max")
        except TypeError:                       # 老版本没有这两个参数
            ocr = PaddleOCR(**kw)
        _OCR[key] = ocr
        return ocr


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


# ── onnxruntime 后端（2026-11-04）────────────────────────────
BACKEND = (os.environ.get("BOOKSYNC_OCR_BACKEND") or "onnx").strip().lower()
"""`onnx`（**默认**，纯 CPU）或 `paddle`（要 GPU 必须人工指定）。

**2026-11-04 主人拍板：默认走 CPU 的 onnx，GPU 只能人工选。**
理由不是"onnx 更好"，是**测试口径**：开发机和图书馆那台都没有 N 卡，
默认走 GPU 时测出来的速度对部署没有意义 —— 看着 5 秒一格，搬到现场变 100 秒。
默认 CPU 之后，"我测到多少、现场就是多少"，要快就显式切：
`BOOKSYNC_OCR_BACKEND=paddle`。

为什么需要这个开关：paddle 在 CPU 上每次预测都有固定开销（实测约 2s/张，
大头是 Python 里的 DB 后处理）。onnxruntime + PP-OCRv6 small 实测
0.96s/本（33 本 ≈ 32s），是 CPU 机器上唯一落在 30 秒量级的组合。
GPU 上用 paddle 更快、且已跑过基线，所以留着这条路，只是不默认开。"""

_RAPID = None
_RAPID_HI = None
_RAPID_LOCK = threading.Lock()


def _get_rapid(hires: bool = False):
    """惰性构建 rapidocr（onnxruntime）。模型首次运行会自动下载。

    `hires=True` 是**卷次补读专用**（2026-11-08，现场 scan 82 的 `(31)`）：
    检测长边放到 2600。册次的字高通常只有索书号一半，1280 长边缩放后
    det 框不出来 —— 实测同一张图：1280 读不到 `(31)`，2000/2600 能读到。
    **只在需要时用**，别当默认：单格耗时 13s → 24s，慢一倍。
    """
    global _RAPID, _RAPID_HI
    cached = _RAPID_HI if hires else _RAPID
    if cached is not None:
        return cached
    with _RAPID_LOCK:
        cached = _RAPID_HI if hires else _RAPID
        if cached is not None:
            return cached
        try:
            from rapidocr import RapidOCR
            from rapidocr.utils.typings import ModelType
        except ImportError as e:                # pragma: no cover
            raise RuntimeError(
                "默认 OCR 后端是 onnx（CPU），需要 rapidocr —— 但**这个解释器**里没有：\n"
                f"    {sys.executable}\n"
                f"  原因：{type(e).__name__}: {e}\n"
                f"  装法：\"{sys.executable}\" -m pip install rapidocr\n"
                "  （装到别的 Python 里不算数 —— 服务跑的是上面这个解释器）\n"
                "  要在有 N 卡的机器上走 GPU：设 BOOKSYNC_OCR_BACKEND=paddle") from e
        m = ModelType(os.environ.get("BOOKSYNC_ONNX_MODEL", "small"))
        # 这两个参数是 2026-11-04 实测出来的，**别删**：
        #   · enable_cpu_mem_arena 默认 False —— 每次 run 都重新分配全部中间张量，
        #     单张 0.95s；打开后 0.75s。
        #   · intra_op_num_threads 默认 -1，实测没吃到多核；显式给 8 之后 0.37s。
        # 两个一起改，33 本从 31s → 12s（真值格仍然 21/32）。
        threads = int(os.environ.get("BOOKSYNC_ONNX_THREADS") or 0) \
            or min(8, os.cpu_count() or 4)
        ocr = RapidOCR(params={
            "Det.model_type": m,
            "Det.limit_type": "max",
            "Det.limit_side_len": int(os.environ.get(
                "BOOKSYNC_DET_LIMIT_HI" if hires else "BOOKSYNC_DET_LIMIT",
                "2600" if hires else "1280")),
            "Rec.model_type": m,
            "Global.use_cls": False,
            "EngineConfig.onnxruntime.enable_cpu_mem_arena": True,
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        })
        if hires:
            _RAPID_HI = ocr
        else:
            _RAPID = ocr
        return ocr


def _read_onnx(images: list[np.ndarray], hires: bool = False) -> list[list[Tok]]:
    """ONNX 后端：det 找框 -> rec 逐框，产出与 paddle 后端相同的 Tok。"""
    ocr = _get_rapid(hires)
    out: list[list[Tok]] = []
    for img in images:
        toks: list[Tok] = []
        try:
            r = ocr(img)
            boxes = r.boxes
            scores = r.scores
            for i, t in enumerate(r.txts or ()):
                if not str(t).strip():
                    continue
                sc = float(scores[i]) if scores is not None and i < len(scores) else 0.0
                h = 0.0
                if boxes is not None and i < len(boxes):
                    p = np.asarray(boxes[i], dtype=np.float32).reshape(-1, 2)
                    h = float(max(np.linalg.norm(p[0] - p[3]), np.linalg.norm(p[1] - p[2])))
                toks.append(Tok(text=str(t), score=sc, h=h))
        except Exception:                        # noqa: BLE001
            toks = []
        out.append(toks)
    return out


def read_volume_strip(bgr: np.ndarray, x: float, width: float,
                      hi: int = 2600) -> str | None:
    """宽裁一条书脊（左右各约 0.9 个书脊宽）读册次 `(n)`。

    为什么不用 `_crop` 的透视裁剪：册次常印在书脊**最边缘**，按轮廓裁会把
    左右半个括号切掉 —— 现场 scan 84 的 `(33)`/`(37)` 就是这样，1280 和
    2600 都读不到，宽裁后两个都能读到（2026-11-08 实测）。
    代价是会连邻本的册次一起读到（`(34)`/`(38)`），所以用
    **框中心是否落在本本书脊范围内**来筛。
    """
    h, w = bgr.shape[:2]
    half = width * 0.9
    x0 = max(0, int(x - half))
    x1 = min(w, int(x + half))
    if x1 - x0 < 20:
        return None
    strip = bgr[:, x0:x1]
    sh, sw = strip.shape[:2]
    scale = hi / float(sh)
    img = cv2.resize(strip, (max(1, int(sw * scale)), hi),
                     interpolation=cv2.INTER_CUBIC)
    ocr = _get_rapid(hires=True)
    try:
        r = ocr(img)
    except Exception:                          # noqa: BLE001
        return None
    boxes = list(r.boxes) if r.boxes is not None else []
    lx = (x - width / 2.0 - x0) * scale       # 本本书脊左边界的放大图坐标
    rx = (x + width / 2.0 - x0) * scale
    for txt, box in zip(list(r.txts or []), boxes):
        t = str(txt).strip()
        if not (t.startswith("(") and t.endswith(")") and t[1:-1].isdigit()):
            continue
        cx = sum(float(p[0]) for p in box) / max(1, len(box))
        if lx <= cx <= rx:                     # 只认落在本本范围内的
            return t
    return None


def read(images: list[np.ndarray], profile: str | None = None,
         hires: bool = False) -> list[list[Tok]]:
    """批量 OCR。返回与 images 等长的列表，每项是该图的文字块。

    单张失败不影响整批（返回空列表）—— 一本书读不出来是正常结果，
    不能让它把整格拖垮。

    2026-11-04：多了一个后端开关 `BOOKSYNC_OCR_BACKEND=onnx`，
    走 onnxruntime（rapidocr + PP-OCRv6 ONNX），给没有 N 卡的机器用。
    两个后端输出同一种 `Tok`，上层（spine/__init__.py）不用知道换过。
    """
    if not images:
        return []
    if BACKEND == "onnx":
        return _read_onnx(images, hires)
    ocr = get_ocr(profile=profile)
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
