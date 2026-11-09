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
import logging
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from ....domain.stocktake.model.valobj import RecognizedBook, RecognizedCell, SeenText
from ....domain.stocktake.model import title_text as G
from . import parse as P
from . import read as R
from . import rectify as X
from .seg import SpineSegmenter

log = logging.getLogger("booksync.recognizer")

# 书标在书脊上的位置：贴着书脊下沿。0.62~1.0 覆盖实测的全部构图
# （25A 系列标签在 0.74~0.93，34B 在 0.75~0.93）。
LABEL_BAND = (0.62, 1.00)
TITLE_BAND = (0.00, 0.58)
LABEL_MIN_SIDE = 1200     # 书标带：字高靠这个撑起来
LABEL_MAX_SIDE = 2600
TITLE_MIN_SIDE = 640      # 书名本来字就大，不用放大太多（省一半时间）
TITLE_MAX_SIDE = 1500

OCR_PROFILE = (os.environ.get("BOOKSYNC_OCR_PROFILE") or "").strip().lower() or None
"""None = 按设备自动选（GPU 用 medium / CPU 用 mobile），见 `read.default_profile()`。

CPU 上 medium 一格要 9 分钟（2026-11-04 实测），所以自动降档；但在 GPU 上
不要手动设成 mobile —— 精度会掉，而且 GPU 本来就不缺这点速度。"""

SKIP_TITLE = (os.environ.get("BOOKSYNC_SKIP_TITLE") or "auto").strip().lower()
"""`auto` = 只有降档（mobile/CPU）时才跳过书名那一趟。

书名只是"人工核对时的线索"，不参与对账也不参与判错；而它要占掉第二趟整批
OCR，在 CPU 上就是一半的时间。GPU 上留着（有它复核更快），CPU 上砍掉。"""

TIMING = (os.environ.get("BOOKSYNC_TIMING") or "1").strip().lower() \
    not in ("0", "false", "no", "off")
"""每格在控制台打分段耗时。**默认开**（设 `BOOKSYNC_TIMING=0` 关）。

现场反馈"OCR 忽快忽慢、电脑明明没动过"，慢的时候没人知道慢在哪。
每格一行汇总（本数 / 读全数 / 总耗 / 每本平均 / 各段），一眼能分清
"算得慢"还是"环境被抢"。日志量：一格一行，700 格 = 700 行。"""


def _decode(image: bytes) -> np.ndarray | None:
    buf = np.frombuffer(image, dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def _skip_title(profile: str) -> bool:
    """要不要跳过书名那一趟。`BOOKSYNC_SKIP_TITLE` 可强制 1/0。"""
    v = SKIP_TITLE
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return profile == "mobile"          # auto：降档了才跳过


def _shelf_levels(spines, height: int) -> int:
    """图里有几层书。按书脊顶端 y 的直方图数"峰"。

    一张合格的输入图只有一层（一格）。两层的时候下面那层必然被截断，
    与其读出几十本错号，不如当场拒掉。阈值取保守值：至少 8 本才判，
    每层至少占 12% 的书、且两层间隔 ≥ 2 个直方档。
    """
    if len(spines) < 8:
        return 1
    tops = np.array([sp.quad[:, 1].min() for sp in spines], dtype=np.float32)
    hist, _ = np.histogram(tops, bins=10, range=(0, max(1, height)))
    thr = max(2, int(len(spines) * 0.12))
    levels, last = 0, -99
    for i, v in enumerate(hist >= thr):
        if v:
            if i - last >= 2:
                levels += 1
            last = i
    return max(1, levels)


def _vol_number(v: str | None) -> int | None:
    """`(27)` → 27。`(1)1` / `(2)` 之外的写法一律 None（不参与序列校验）。"""
    if not v or not v.startswith("("):
        return None
    k = v.find(")")
    if k < 0:
        return None
    s = v[1:k]
    return int(s) if s.isdigit() else None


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
        prof = OCR_PROFILE or R.default_profile()
        log.info("spine 引擎：OCR 档位=%s，书名趟=%s，后端=%s（%s / %s）",
                 prof, "关" if _skip_title(prof) else "开", R.BACKEND,
                 "env" if OCR_PROFILE else "auto", SKIP_TITLE)

    # ── 端口 ────────────────────────────────────────────────

    def recognize(self, image: bytes, main_class: str = "J") -> RecognizedCell:
        t0 = time.time()
        _t = [t0]
        _parts: dict[str, float] = {}

        def _mark(what: str) -> None:
            """分段计时。默认开（`BOOKSYNC_TIMING=0` 关）。"""
            if not TIMING:
                return
            now = time.time()
            dt = now - _t[0]
            _t[0] = now
            _parts[what.split()[0]] = dt
            log.warning("[timing] %-14s %.2fs（累计 %.2fs）", what, dt, now - t0)

        bgr = _decode(image)
        if bgr is None:
            raise ValueError("图片解不开（不是有效的 jpg/png）")
        profile = OCR_PROFILE or R.default_profile()
        _mark("decode")

        seg = self._segmenter()
        spines = seg(bgr)
        _mark("分割 %d本" % len(spines))

        # 一张图只该有一格（一层）。拍出两层来的话，下面那层的书脊被图底截断，
        # 书标带取不到 → 会产出几十本"有书没号"的垃圾，而且**一声不吭**。
        # 实测 25A-6-2（4624×3468，两层）：切出 67 本，后 24 本全错。
        # 宁可拒掉让人重拍，也不能交一份看起来正常的错结果。
        lvl = _shelf_levels(spines, bgr.shape[0])
        if lvl >= 2:
            raise ValueError(
                "这张图里有 %d 层书（切出 %d 本）。系统一次只认一格 —— "
                "请重拍时只框住一层，或先裁成一格的图。" % (lvl, len(spines)))

        # ── 第一趟：书标带，专门读索书号 ──
        # 为什么不整条书脊一次读完：整条读完要把 2100px 压进 2400px 的长边，
        # 小小的书标（只占书脊下 1/3）被压成 40px 字高，检测直接漏掉 ——
        # 实测 1处理.jpg 有 7 本就因此"书名读到了、索书号一个没读到"。
        label_crops = [self._crop(sp, bgr, LABEL_BAND, LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                       for sp in spines]
        valid = [(i, c) for i, c in enumerate(label_crops) if c is not None]
        pages = R.read([c for _, c in valid], profile=profile)
        tok_map = {i: pages[k] for k, (i, _) in enumerate(valid)}
        _mark("首趟 %d本" % len(valid))

        parsed = []
        retry_idx, retry_crops = [], []
        for i, sp in enumerate(spines):
            toks = tok_map.get(i, [])
            p = P.parse(toks, main_class)
            parsed.append((p, toks))

        # ★ 主类自检（2026-11-07 现场）：调用方给的主类错了，整面 0 个分类号。
        # 实测 17B 是 G 类、19B/20A 是 H 类，被按 J/I 读 → 每张 18~43 条读数、
        # 有号 0 条；更糟的是 `H319.9` 去掉小数点正好是合法种次号 `H3199`，
        # 于是"种次号读到了、分类号没有"。**按读到的东西纠正，不靠架号硬编码。**
        main_class, switched = self._fix_main_class(parsed, main_class)
        if switched:
            parsed = [(P.parse(toks, main_class), toks) for _, toks in parsed]
            log.warning("[主类] 先验错了 → 按读数改用 %s（本面 %d 本）",
                        main_class, len(parsed))

        for i, sp in enumerate(spines):
            p, toks = parsed[i]
            if not (p.cls and p.cutter):       # 没读全的，把带往上挪一点再读一次
                c2 = self._crop(sp, bgr, (0.50, 0.92), LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                if c2 is not None:
                    retry_idx.append(i)
                    retry_crops.append(c2)

        _retry_pages = R.read(retry_crops, profile=profile)
        _mark("重试 %d本" % len(retry_crops))
        for i, toks in zip(retry_idx, _retry_pages):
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
                # "猜的"标记跟着号码走：谁提供号，就记谁的那份原文
                cutter_guessed_from=(p_old.cutter_guessed_from if p_old.cutter
                                     else p_new.cutter_guessed_from),
            ), toks_old + toks)

        # ── 还没读全的，最后来一趟 CLAHE 增强（浅色书脊上的白标签靠它）──
        still = [i for i, (p, _) in enumerate(parsed) if not (p.cls and p.cutter)]
        if still:
            clahe_crops = []
            for i in still:
                c = self._crop(spines[i], bgr, LABEL_BAND, LABEL_MIN_SIDE, LABEL_MAX_SIDE)
                if c is not None:
                    clahe_crops.append(R.clahe(c))
            _clahe_pages = R.read(clahe_crops, profile=profile)
            _mark("CLAHE %d本" % len(clahe_crops))
            for i, toks in zip(still, _clahe_pages):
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
                    cutter_guessed_from=(p_old.cutter_guessed_from if p_old.cutter
                                         else p_new.cutter_guessed_from),
                ), toks_old + toks)

        # ── 兜底：首位字母整个丢了的书（只剩 `57` 这种纯数字），
        #    用**本格已读出的首字母**补回去（同一排的号通常同段）。
        #    实测 23B-10-2 有一本只剩 `57`，整格其余号都以 J 开头 → 补成 J57。
        #    本格一个号都没读出来时不补（没有上下文，补了就是随机）。
        no_cut = [i for i, (p, _) in enumerate(parsed) if not p.cutter]
        if no_cut:
            heads = Counter(p.cutter[0] for p, _ in parsed
                            if p.cutter and p.cutter[:1].isalpha())
            hint = heads.most_common(1)[0][0] if heads else None
            if hint:
                for i in no_cut:
                    p_old, toks = parsed[i]
                    p_new = P.parse(toks, main_class, head_hint=hint)
                    if p_new.cutter and not p_old.cutter:
                        parsed[i] = (P.Parsed(
                            cls=p_old.cls or p_new.cls,
                            cls_conf=p_old.cls_conf if p_old.cls else p_new.cls_conf,
                            cutter=p_old.cutter or p_new.cutter,
                            cutter_conf=(p_old.cutter_conf if p_old.cutter
                                         else p_new.cutter_conf),
                            volume=p_old.volume or p_new.volume,
                            title=p_old.title or p_new.title,
                            others=tuple(dict.fromkeys(p_old.others + p_new.others)),
                            cutter_guessed_from=p_new.cutter_guessed_from,
                        ), toks)

        # ── 粘连兜底（2026-11-09，32A-3-2 第 12 本 `海南S177社`）────────────
        # 书标上「出版社名」和种次号印在同一竖列时，OCR 的检测框会把两段并成一个，
        # 号就不再是独立文字块（放大 2×/3×、旋转 90°、只裁半宽，实测都分不开，
        # 见 HANDOFF §6）。只能在文字层面把号捞出来。
        # 只救这一类：整本**没号**、但原文里有"含中文且带号形状"的段。
        # **捞出来不直接用** —— 同一次读数可能框进邻本（obs 2410 里就有隔壁的 S215A），
        # 所以要和同格已读出的号比一遍：同分类号出现过 → 全格出现次数多 →
        # 编辑距离近。一个都对不上就不填（凭空造号比空着糟）。
        _glued = []
        for i, (p, toks) in enumerate(parsed):
            if p.cutter:
                continue
            cands, src = [], {}
            for t in toks:
                for v in G.cutter_in_glued(t.text):
                    if v not in cands:
                        cands.append(v)
                        src[v] = t.text
            if cands:
                _glued.append((i, cands, src))
        if _glued:
            _all = Counter(p.cutter for p, _ in parsed if p.cutter)
            _by_cls = {}
            for p, _ in parsed:
                if p.cutter:
                    _by_cls.setdefault(p.cls, Counter())[p.cutter] += 1
            for i, cands, src in _glued:
                p_old, toks = parsed[i]
                pool = {v: (n, _by_cls.get(p_old.cls, Counter()).get(v, 0))
                        for v, n in _all.items()}
                best = G.pick_nearest(cands, pool)
                if not best:
                    continue
                log.warning("[粘连兜底] 第 %d 本：原文 %r → 号 %s（猜，标待确认）",
                            i + 1, src.get(best), best)
                parsed[i] = (P.Parsed(
                    cls=p_old.cls,
                    cls_conf=p_old.cls_conf,
                    cutter=best,
                    # 置信度给低：这是"从别人的字里捞出来的"，不是读出来的
                    cutter_conf=min(p_old.cutter_conf or 0.0, 0.50),
                    volume=p_old.volume,
                    title=p_old.title,
                    others=p_old.others,
                    cutter_guessed_from=src.get(best),
                ), toks)

        # ── 卷次补读（2026-11-08，现场 scan 82 的 `(31)`）────────────
        # 触发面很窄，只救这一类：cls/cutter 都读到、但 volume 空，
        # 而**同格同种次号的其他本有卷次**（说明这是一套多卷书，卷次本该存在）。
        # 册次有两种读不到的原因（2026-11-08 实测，scan 82 / 84）：
        #   ① 字高只有索书号一半，1280 缩放后 det 框不出来 → 2600 能救（`(31)`）；
        #   ② 印在书脊**最边缘**，按轮廓裁会把半个括号切掉 → 必须宽裁 + 按框位置筛
        #      （`(33)`/`(37)`：(31) 那种透视裁法在 2600 下仍然读不到）。
        # 只补 volume，不动 cls/cutter。
        _has_vol = {p.cutter for p, _ in parsed if p.volume and p.cutter}
        _need_vol = [i for i, (p, _) in enumerate(parsed)
                     if p.cls and p.cutter and not p.volume and p.cutter in _has_vol]
        if _need_vol:
            _mark("卷次补读 %d本" % len(_need_vol))
            for i in _need_vol:
                sp = spines[i]
                _v = R.read_volume_strip(bgr, float(sp.x), float(sp.width_px))
                if not _v:
                    continue
                p_old, toks_old = parsed[i]
                # 序列校验：补出来的卷次必须和左右**同种次号**的邻居连得上
                # （左 +1 = 右 −1）。连不上说明多半读到了邻本的册次 —— 宁可空着，
                # 假卷次比没卷次糟（会把书归到错误的卷）。只在左右都是纯 `(n)`
                # 时校验；`(1)1`/`(1)2` 这种册次型跳过，免得误杀。
                _n = _vol_number(_v)
                if _n is not None:
                    _l = _r = None
                    for j in range(i - 1, -1, -1):
                        pj, _ = parsed[j]
                        if pj.cutter == p_old.cutter and _vol_number(pj.volume) is not None:
                            _l = _vol_number(pj.volume)
                            break
                    for j in range(i + 1, len(parsed)):
                        pj, _ = parsed[j]
                        if pj.cutter == p_old.cutter and _vol_number(pj.volume) is not None:
                            _r = _vol_number(pj.volume)
                            break
                    if _l is not None and _r is not None and not (_n == _l + 1 == _r - 1):
                        continue
                    if _l is not None and _r is None and _n != _l + 1:
                        continue
                    if _l is None and _r is not None and _n != _r - 1:
                        continue
                parsed[i] = (P.Parsed(
                    cls=p_old.cls,
                    cls_conf=p_old.cls_conf,
                    cutter=p_old.cutter,
                    cutter_conf=p_old.cutter_conf,
                    volume=_v,
                    title=p_old.title,
                    others=p_old.others,
                    cutter_guessed_from=p_old.cutter_guessed_from,
                ), toks_old)

        # ── 书名补读（2026-11-08）：同号多卷、卷次又没读到时，只补这几本 ──
        # 场景：一格里 7 本都是 `I247.59/L520`，卷次被书标盖住看不到；
        # 而书目库里这个号对应 5 卷不同的书（画中消失/水中消失/…），只能靠书名对。
        # 全量开书名趟要多 8 秒/格（CPU 实测），这里只读需要的几本。
        titles: dict = {}
        _multi = Counter((p.cls, p.cutter) for p, _ in parsed
                         if p.cls and p.cutter and not p.volume)
        _need_title = [i for i, (p, _) in enumerate(parsed)
                       if p.cls and p.cutter and not p.title
                       and _multi[(p.cls, p.cutter)] >= 2]
        if _need_title and _skip_title(profile):
            _tc = []
            for i in _need_title:
                c = self._crop(spines[i], bgr, TITLE_BAND, TITLE_MIN_SIDE, TITLE_MAX_SIDE)
                if c is not None:
                    _tc.append((i, c))
            if _tc:
                _tp = R.read([c for _, c in _tc], profile=profile)
                _mark("书名补读 %d本" % len(_tc))
                for (i, _), toks in zip(_tc, _tp):
                    if toks:
                        # 塞进 `titles`，下面 `_to_book` 会挑字高最大的那条当书名
                        titles[i] = toks

        # ── 第二趟：书脊上部，专门读书名（低分辨率，只为"人核对时有线索"）──
        # CPU 上这一趟要占掉整格一半的时间（2026-11-04 实测），而书名不参与
        # 对账也不参与判错 → 降档时默认跳过，读完的号一个不少。
        if not _skip_title(profile):
            title_crops = [self._crop(sp, bgr, TITLE_BAND, TITLE_MIN_SIDE, TITLE_MAX_SIDE)
                           for sp in spines]
            valid_t = [(i, c) for i, c in enumerate(title_crops) if c is not None]
            tpages = R.read([c for _, c in valid_t], profile=profile)
            _mark("书名 %d本" % len(valid_t))
            titles = {i: p for (i, _), p in zip(valid_t, tpages)} if valid_t else {}

        # 跳过书名趟时，书名也**不许**从书标带的碎片里拼出来：
        # 那上面只有索书号，硬凑出来的是 `M000` / `CML` / `woob` 这种噪声，
        # 复核的人会把它当成真的书名看（2026-11-04 实测反馈）。
        books = tuple(
            self._to_book(sp, p, toks, titles.get(i, []),
                          # 书名趟跳过时，只有**按需补读**过的那几本才保留书名
                          keep_title=(not _skip_title(profile)) or (i in titles))
            for i, (sp, (p, toks)) in enumerate(zip(spines, parsed)))
        books = self._drop_slivers(books, spines)
        code, bpx = self._cell_code(image)
        _mark("条码 %s" % (code or "无"))

        if TIMING:
            total = time.time() - t0
            n_full = sum(1 for b in books if b.is_complete)
            log.warning(
                "[识别] %d 本 · 读全 %d · 总耗 %.1fs（每本 %.0fms）"
                " ｜ 解码 %.2f 分割 %.2f 首趟 %.2f 重试 %.2f 增强 %.2f 条码 %.2f",
                len(books), n_full, total, total * 1000 / max(1, len(books)),
                _parts.get("decode", 0.0), _parts.get("分割", 0.0),
                _parts.get("首趟", 0.0), _parts.get("重试", 0.0),
                _parts.get("CLAHE", 0.0), _parts.get("条码", 0.0))

        return RecognizedCell(
            cell_code=code,
            barcode_px=bpx,
            books=books,
            orphans=(),                       # 逐本裁图，不存在"归不到书"的文字
            elapsed_ms=int((time.time() - t0) * 1000),
        )

    # ── 内部 ────────────────────────────────────────────────

    # 分类号的形状（不带主类约束）：用来从读数里投票选主类
    _CLASS_SHAPE = re.compile(r"^([A-Z])\d{1,3}(?:\.\d{1,3})?(?:-\d{1,3})?$")

    @classmethod
    def _fix_main_class(cls, parsed, main_class: str):
        """分类号命中率太低 = 主类先验错了，按**读到的字母**重选。

        为什么不由调用方给准：主类来自"架号段"或"馆方清单"，两者都可能过时或缺失
        （实测 4 楼 17~20 架是 G/H 类，而代码里只登记了"I 类 20~33 架"）。
        读数本身是最硬的证据：一整面几十本书标都以 H 开头，主类就不可能是 J。

        只在**明显不对**时才换（命中率 < 30% 且新主类足够集中），
        否则一本读不出就换主类，会把好结果搞坏。
        """
        n = len(parsed)
        if n == 0:
            return main_class, False
        hit = sum(1 for p, _ in parsed if p.cls)
        if hit >= max(2, n * 0.3):
            return main_class, False           # 命中率正常，不动

        heads: Counter = Counter()
        for _, toks in parsed:
            for t in toks:
                m = cls._CLASS_SHAPE.match(P.normalize(t.text))
                if m:
                    heads[m.group(1)] += 1
        if not heads:
            return main_class, False

        best, cnt = heads.most_common(1)[0]
        if best == main_class:
            return main_class, False
        # 新主类必须够集中（至少 3 段、且占全部候选的 40%），否则可能是噪声
        if cnt < 3 or cnt < sum(heads.values()) * 0.4:
            return main_class, False
        return best, True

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
                 title_toks: list[P.Tok], keep_title: bool = True) -> RecognizedBook:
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
            title=(self._pick_title(title_toks) or p.title) if keep_title else None,
            fragments=frags,
            # 种次号是**猜的**时，把修复前的原文放在这里（如 `JOOOL`）。
            # 前端据此标「待确认」—— 猜的号可以参与对账，但绝不能显示成"正确"。
            alternatives=((p.cutter_guessed_from,) if p.cutter_guessed_from else ()),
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
