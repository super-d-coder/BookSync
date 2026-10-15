# -*- coding: utf-8 -*-
"""免分割读取：裁带 -> 分段落 -> 逆时针转 90° -> PaddleOCR -> 坐标反推。

【为什么可以不做书脊分割】
书脊之间的边界在密集区肉眼不可见（暗缝检测实测只出 24 条，需要 32 条），
但「文字行」始终是清晰的。把整条带逆时针转 90° 之后：
  · 竖排文字变成横排（PaddleOCR 的原生场景，方向分类器能兜住 180°）；
  · 一本书天然占据一整行。
于是「按书切分」这个 2D 实例分割问题，被降维成「文本行检测」——
而后者正是 OCR 训练得最充分的能力，且不需要任何自备权重。
全程保持原图分辨率（不缩放），字高约 40 px。

【坐标反推】
段图尺寸 (h_seg, w_seg)，逆时针转 90° 之后尺寸为 (w_seg, h_seg)。
旋转后的 x 坐标对应源图的 y（行），
旋转后的 y 坐标对应源图的 x（列），但方向相反：
    src_x_in_seg = w_seg - 1 - dst_y
这个映射是本模块唯一的「数学」，其余都是调用。
"""
import os
import sys
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

from dataclasses import dataclass
from typing import List

import cv2
import numpy as np

from . import config as C


@dataclass
class Hit:
    """一个文本块；x 是它在原图上所属书本的横向位置。

    h = 该文本行的字符高度（原图坐标系，px）。旋转 90° 后一条文本行的
    「行高」正好等于原竖排文字的「字号」—— 这是书名结构化的关键信号
    （书名通常比系列名 / 作者 / 出版社印得大）。
    variant = 这条命中来自哪一路图像（原图 / CLAHE 增强）。
    """
    x: float
    y: float
    text: str
    score: float
    seg: int
    h: float = 0.0
    variant: str = "orig"

    def __repr__(self):
        return f"Hit(x={self.x:.0f}, {self.score:.2f}, {self.text!r})"


def load_image(path, orient=True):
    """读图；cv2.imread 不认 Windows 中文路径，失败时走 imdecode 兜底。

    默认会把图转成「层板水平」的朝向 —— 竖着拍的照片（如 data/book/2.jpg）
    不纠正的话定位逻辑的前提就不成立，效果等于零。
    """
    img = cv2.imread(str(path))
    if img is None:
        img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is not None and orient:
        from reader2 import locate          # 函数内导入，避免循环依赖
        img, _ = locate.orient(img)
    return img


_OCR = None
_OCR_KEY = None
_DLL_DONE = False
_OCR_LOCK = None

MOBILE = dict(text_detection_model_name="PP-OCRv5_mobile_det",
              text_recognition_model_name="PP-OCRv5_mobile_rec")


def prewarm():
    """后台线程预热：import paddleocr + 构建 OCR 实例（合计约 6s）。

    主线程同时去做读图 / 条码 / 定位（纯 CPU 工作），两边完全重叠。
    get_ocr() 与预热线程共用 _OCR_LOCK，不会重复构建。
    """
    import threading

    def _load():
        try:
            get_ocr()
        except Exception:
            pass
    threading.Thread(target=_load, daemon=True).start()


def _ensure_nvidia_dll_path():
    """paddle-gpu 的 pip 版 cudnn/cublas 装在 site-packages/nvidia/*/bin，
    而 paddle 的动态加载器在 Windows 上只认 PATH —— 进程级补上（幂等）。

    实测缺这步：`cudnn64_9.dll error 126`（DLL 在，paddle 找不到）。
    """
    global _DLL_DONE
    if _DLL_DONE:
        return
    _DLL_DONE = True
    from pathlib import Path
    base = Path(sys.executable).parent.parent / "Lib" / "site-packages" / "nvidia"
    if not base.is_dir():
        return
    bins = [str(p) for p in base.glob("*" + "/bin") if p.is_dir()]
    if bins:
        os.environ["PATH"] = os.pathsep.join(bins) + os.pathsep + os.environ.get("PATH", "")
        for b in bins:
            try:
                os.add_dll_directory(b)
            except (AttributeError, OSError):
                pass


def get_ocr(model: str = None):
    """惰性构建 PaddleOCR（首次调用要加载模型）。

    和学长脚本保持一致的两个关键点：
      · enable_mkldnn=False —— Windows 下 paddle 3.x 的 oneDNN 推理有 PIR bug；
      · use_doc_orientation_classify / use_doc_unwarping=False ——
        文档级预处理会在内部旋转图像，导致返回的框坐标与输入图不再对应。
        我们已有自己的旋转方案，必须关掉。

    model="mobile" 时换轻量模型：实测同一张图推理 20.49s → 4.87s，检出块数相同。
    """
    global _OCR, _OCR_KEY, _OCR_LOCK
    model = model or C.OCR_MODEL
    if _OCR is not None and _OCR_KEY == model:
        return _OCR
    if _OCR_LOCK is None:
        import threading
        _OCR_LOCK = threading.Lock()
    with _OCR_LOCK:
        if _OCR is not None and _OCR_KEY == model:
            return _OCR
        _ensure_nvidia_dll_path()
        from paddleocr import PaddleOCR
        kw = dict(lang="ch", use_textline_orientation=True, enable_mkldnn=False,
                  use_doc_orientation_classify=False, use_doc_unwarping=False)
        if model == "mobile":
            kw.update(MOBILE)
        try:
            _OCR = PaddleOCR(**kw, text_det_limit_side_len=C.DET_LIMIT,
                             text_det_limit_type="max")
        except TypeError:
            # 老版本不接受 limit 参数：退化用默认值（会损失一部分字高）
            _OCR = PaddleOCR(**kw)
        _OCR_KEY = model
        return _OCR


def _unpack(page):
    """兼容 paddleocr 3.x 的 dict 风格结果与更老的结构。"""
    if isinstance(page, dict):
        return (list(page.get("rec_texts") or []),
                list(page.get("rec_scores") or []),
                list(page.get("rec_polys") or []))
    try:
        return (list(page["rec_texts"]), list(page["rec_scores"]), list(page["rec_polys"]))
    except Exception:
        return [], [], []


def segment_bounds(W, nseg=None, overlap=None):
    """算出水平分段边界 [(x0, x1), ...]。

    分段是为了控制旋转后的长边：段越窄，旋转后越矮，OCR 内部越不会缩放。
    重叠是为了避免某本书正好落在分段缝上被切断（实测会把首字吃掉）。
    """
    nseg = nseg or C.NSEG
    overlap = C.OVERLAP if overlap is None else overlap
    segw = W // nseg
    return [(max(0, i * segw - overlap), min(W, (i + 1) * segw + overlap))
            for i in range(nseg)]


def enhance_clahe(bgr, clip=None, tile=None):
    """LAB 空间 L 通道 CLAHE（与学长 book_ocr.py 同款）。

    治「浅色字印在浅色底」：对比度拉开后，形近误读（腰故→腰鼓）会消失。
    """
    clip = C.CLAHE_CLIP if clip is None else clip
    tile = C.CLAHE_TILE if tile is None else tile
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=clip, tileGridSize=(tile, tile))
    return cv2.cvtColor(cv2.merge((clahe.apply(l), a, b)), cv2.COLOR_LAB2BGR)


def scan_segment(img, y0, y1, x0, x1, zoom=1.0, seg_idx=0, variant="orig") -> List[Hit]:
    """扫一段。**独立可并发调用** —— prefetch 就是靠并行它把整批图跑完的。

    坐标反推：段图 (h_seg, w_seg) 逆时针转 90° 后为 (w_seg, h_seg)，
    转后图的 y 坐标反向对应源图的 x：src_x = w_seg - 1 - dst_y。

    variant="clahe" 时对旋转后的图做 CLAHE 增强再送 OCR（多路投票的第二路）。
    """
    band = img[y0:y1, :]
    seg = band[:, x0:x1]
    w_seg = seg.shape[1]
    rot = cv2.rotate(seg, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if zoom != 1.0:
        rot = cv2.resize(rot, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    if variant == "clahe":
        rot = enhance_clahe(rot)

    texts, scores, polys = _unpack(get_ocr().predict(rot)[0])
    hits: List[Hit] = []
    for t, s, p in zip(texts, scores, polys):
        arr = np.asarray(p, dtype=float)
        dst_y = float(arr[:, 1].mean()) / zoom
        dst_x = float(arr[:, 0].mean()) / zoom
        hh = (float(arr[:, 1].max()) - float(arr[:, 1].min())) / zoom  # 行高=字号
        hits.append(Hit(x=x0 + (w_seg - 1 - dst_y), y=y0 + dst_x,
                        text=str(t).strip(), score=float(s), seg=seg_idx,
                        h=hh, variant=variant))
    return hits


def merge_variants_all(groups: List[List[Hit]], tol=None):
    """N 路投票合并（多数派优先）。返回 (merged_hits, disputes)。

    输入：每一路变体各自的 Hit 列表（每路内部已 dedup）。
    聚类：以每组的**首个**命中为锚点，x 距锚点 <= tol 的归一组
    （锚点式而非链式 —— 链式会把书内相邻 4~5 px 的两行串成一串）。
    组内裁决：
      · 某文本被 >=2 路读到 → 多数派胜（同票数比最高置信度）；
      · 无多数派 → 取置信度最高者。
    只有一路读到的行原样保留（并集，不丢块）。

    disputes = 有分歧的簇（同一物理位置出现 >=2 种文本）——
    交给 third_pass 裁剪放大重读，做 3 选 2 仲裁。

    ⚠ tol 必须显著小于「书内相邻文本块」间距（实测 4~5 px）。
    跨变体同一行的 x 差实测 <= 2~3 px。
    """
    tol = C.VOTE_X if tol is None else tol
    hits = [h for g in groups for h in g]
    hits.sort(key=lambda h: h.x)
    clusters: List[List[Hit]] = []
    for h in hits:
        if clusters and h.x - clusters[-1][0].x <= tol:
            clusters[-1].append(h)
        else:
            clusters.append([h])

    out: List[Hit] = []
    disputes: List[List[Hit]] = []
    for cl in clusters:
        if len({h.text for h in cl}) > 1:
            disputes.append(cl)
        if len(cl) == 1:
            out.append(cl[0])
            continue
        by_text: dict = {}
        for h in cl:
            by_text.setdefault(h.text, []).append(h)
        best_key, best_hits = None, None
        for t, hs in by_text.items():
            n_var = len({getattr(h, "variant", "orig") for h in hs})
            key = (n_var, max(h.score for h in hs))
            if best_key is None or key > best_key:
                best_key, best_hits = key, hs
        out.append(max(best_hits, key=lambda h: h.score))
    out.sort(key=lambda h: h.x)
    return out, disputes


def merge_variants(A: List[Hit], B: List[Hit], tol=None) -> List[Hit]:
    """两路合并（merge_variants_all 的特例，保留旧接口）。"""
    return merge_variants_all([A, B], tol)[0]


def prewarm_import():
    """后台线程预 import paddleocr（实测约 4~5s）。

    主线程同时去做读图 / 条码 / 定位（纯 CPU 工作），两边重叠 ——
    Python 的 import 锁保证 get_ocr() 里真正的 import 会安全地等它完成。
    """
    import threading

    def _load():
        try:
            import paddleocr  # noqa: F401
        except Exception:
            pass
    threading.Thread(target=_load, daemon=True).start()


def third_pass(img, y0, y1, disputes, up=3.0, pad=40, max_windows=12) -> List[Hit]:
    """第三路仲裁：对有分歧的位置，从**原图**裁小窗 → 旋转 → 放大 up 倍 → 重读。

    只裁争议处（每窗约「带高 × 100px」）。小窗放大后字高 ~130px+，
    是三路里分辨率最高的一路 —— 它更像「裁判」。
    所有窗**一次性批量提交** predict（49 次单独调用 → 1 次，省下逐次的开销）。
    """
    wins = []
    for cl in disputes[:max_windows]:
        xs = [h.x for h in cl]
        wx0 = max(0, int(min(xs) - pad))
        wx1 = int(max(xs) + pad)
        crop = img[y0:y1, wx0:wx1]
        if crop.size == 0:
            continue
        rot = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
        rot = cv2.resize(rot, None, fx=up, fy=up, interpolation=cv2.INTER_CUBIC)
        wins.append((wx0, crop.shape[1], rot))
    if not wins:
        return []
    pages = list(get_ocr().predict([w[2] for w in wins]))
    hits: List[Hit] = []
    for (wx0, w_crop, _), page in zip(wins, pages):
        texts, scores, polys = _unpack(page)
        for t, s, p in zip(texts, scores, polys):
            arr = np.asarray(p, dtype=float)
            dst_y = float(arr[:, 1].mean()) / up
            dst_x = float(arr[:, 0].mean()) / up
            hh = (float(arr[:, 1].max()) - float(arr[:, 1].min())) / up
            hits.append(Hit(x=wx0 + (w_crop - 1 - dst_y), y=y0 + dst_x,
                            text=str(t).strip(), score=float(s), seg=-1,
                            h=hh, variant="crop"))
    return hits


def scan_band(img, y0, y1, nseg=None, overlap=None, zoom=1.0, verbose=True,
              variants=None) -> List[Hit]:
    """扫一条水平带；variants 里有几路就跑几遍，最后投票合并。"""
    variants = variants or ["orig"]
    per = {v: [] for v in variants}
    for i, (x0, x1) in enumerate(segment_bounds(img.shape[1], nseg, overlap)):
        for v in variants:
            part = scan_segment(img, y0, y1, x0, x1, zoom, i, variant=v)
            per[v].extend(part)
        if verbose:
            print(f"    seg{i} x=[{x0},{x1}) -> " +
                  " ".join(f"{v}:{len(per[v])}" for v in variants) + " 块")
    for v in variants:
        per[v].sort(key=lambda h: h.x)
    hits, _ = merge_variants_all([per[v] for v in variants])
    hits.sort(key=lambda h: h.x)
    return hits


def dedup(hits, tol=None) -> List[Hit]:
    """重叠段的重复命中：同一文本块会以几乎相同的 x 被命中两次。

    以 x 相邻为判据（严格按 x 排序后线性扫描），保留分数高的那条。
    注意 tol 必须明显小于「一本书的宽度」与「书内两块的间距」，否则会误并。
    """
    tol = C.DEDUP_X if tol is None else tol
    out: List[Hit] = []
    for h in sorted(hits, key=lambda z: (z.x, -z.score)):
        if out and abs(h.x - out[-1].x) <= tol:
            if h.score > out[-1].score:
                out[-1] = h
            continue
        out.append(h)
    return out


def cluster(hits, gap=None) -> List[List[Hit]]:
    """1D 聚类：相邻块 x 间隙超过 gap，就认为换了一本书。

    实测依据：同一本书内部的文本块 x 差 < 20 px（分类号与种次号是相邻行，
    转 90° 后成为相邻的 x），而相邻书本之间相差约 110~200 px。
    """
    gap = C.CLUSTER_GAP if gap is None else gap
    groups: List[List[Hit]] = []
    for h in hits:
        if groups and h.x - groups[-1][-1].x <= gap:
            groups[-1].append(h)
        else:
            groups.append([h])
    return groups


def read_cell_codes(img, nstrip: int = 7, enhance: bool = True) -> List[str]:
    """读取贴在层板上的 Code 128 格位码（如 34B-5-2）。

    这是整条链路里最可靠的一环：不需要模型、不需要切分、不需要推断。
    语义：34B = 34 架 B 面（与馆方架位号「21架A面」同体系）÷ 层 ÷ 格。

    实测踩过两个坑，所以这里做了三层兜底：
      ① **不能只在整图上读** —— `1处理.jpg`(4470x2430) 整图返回空，
         裁出层板那条窄带立刻读到 `34B-5-2`。条码相对整图太小，检测器会漏。
         → 按高度分 nstrip 条逐带扫（相邻带重叠半格，避免条码落在切缝上）。
      ② **朝向敏感** —— `2.jpg` 是竖版(3468x4624)，在原样上能读，
         旋转 90° 后反而读不出。→ 原图与旋转 90° 各扫一遍；
         但原朝向已读到时**跳过旋转**（提速，语义不变）。
      ③ **高压缩 JPEG 会把条码细节压坏** —— `2处理.jpg`(10.3MP 仅 1MB)
         整带读不出，但放大 + Otsu 二值化后能读出 `34B-5-3`。→ 加一路增强，
         且只在「本带原样没读到」时才做（按需）。

    顺序仍是从上往下扫，返回顺序不变（最后一个 = 最下层板 = 本格，report 依赖）。
    """
    try:
        import zxingcpp
    except ImportError:
        return []
    seen, out = set(), []

    def _collect(im):
        for r in zxingcpp.read_barcodes(im):
            t = (r.text or "").strip()
            if t and t not in seen:
                seen.add(t)
                out.append(t)

    for base in (img, cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)):
        H = base.shape[0]
        step = max(1, H // nstrip)
        for i in range(nstrip):
            y0 = max(0, i * step - step // 2)
            y1 = min(H, (i + 1) * step + step // 2)
            strip = base[y0:y1, :]
            before = len(out)
            _collect(strip)
            if enhance and len(out) == before:
                grey = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
                _, bw = cv2.threshold(grey, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                _collect(cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR))
        if out:
            break   # 原朝向已读到（通常的横版情形），不再扫旋转朝向
    return out
