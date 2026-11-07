# -*- coding: utf-8 -*-
"""把内置引擎包成一个纯函数：bytes -> RecognizedCell。

这是整套系统里**唯一**调用引擎的地方。引擎在 `engine/` 子包里（原 reader2，
2026-10-29 并入 infrastructure），改动它必须跑真值格验证：`1处理.jpg` 应为
**31 条 / 28 正确**，变了就说明改坏了。

第一版走 run_all.run()，代价是中间产物要落盘（引擎按文件路径工作）。
但落盘目录被重定向到 `booksync/data/cache/`，仓库里一行不写。

以后想快，可以绕开 run_all 直调 locate/scan/build —— 但那是优化，
现在优先保证"链路通、结果和旧链路一致"。
"""
import hashlib
import io
import shutil
import sys
import time
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Optional

from ...domain.stocktake.model.valobj import RecognizedBook, RecognizedCell, SeenText

CELL_CODE_MIN_LEN = 6


class RecognizerError(RuntimeError):
    """引擎跑不动（读不到图、定位失败、内部异常）。**不是"读不出来书"** ——
    那属于正常结果，返回空 books 而不是抛错。"""


class PaddleRecognizer:
    """IRecognizerPort 的实现。底层是整带直读链路（不切书，转 90° 后按文本行读）。"""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.tmp_dir = self.data_dir / "tmp"
        self.cache_dir = self.data_dir / "cache"
        for d in (self.tmp_dir, self.cache_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ── 主入口 ──────────────────────────────────────────────

    def recognize(self, image: bytes, main_class: str = "J") -> RecognizedCell:
        """main_class：本面的主类字母。分类号判别全靠它（J 面传 I 会整面 0 本）。

        为什么不让引擎自己猜：面的类号范围是馆方事实（25A=I、34B=J），
        调用方（ReadingService）从馆方清单/架号段拿得到，引擎拿不到。
        """
        t0 = time.time()

        # 用内容哈希当文件名：同一张图第二次跑会命中引擎自己的扫描缓存，
        # 也避免"两次拍摄同名导致串结果"（旧系统踩过 7 次）。
        sha = hashlib.sha256(image).hexdigest()[:16]
        img_path = self.tmp_dir / f"{sha}.jpg"
        if not img_path.exists():
            img_path.write_bytes(image)

        try:
            result = self._run_engine(img_path, main_class)
        except SystemExit as e:
            raise RecognizerError(str(e) or "引擎中止") from e
        except Exception as e:                    # noqa: BLE001 —— 引擎内部什么都可能抛
            raise RecognizerError(f"{type(e).__name__}: {e}") from e

        cell = self._to_cell(result, elapsed_ms=int((time.time() - t0) * 1000))
        return cell

    # ── 内部 ────────────────────────────────────────────────

    def _run_engine(self, img_path: Path, main_class: str) -> dict:
        from .engine import config as C
        from .engine.run_all import run as engine_run

        # 把引擎的产物目录搬到 booksync/data/cache，仓库里不落任何东西。
        # C.OUT_DIR 是模块级变量，运行时改它不影响引擎代码本身。
        C.OUT_DIR = self.cache_dir
        C.OUT_DIR.mkdir(parents=True, exist_ok=True)

        buf = io.StringIO()
        with redirect_stdout(buf):
            result = engine_run(img_path, use_truth=False, main_class=main_class)
        return result

    def _to_cell(self, result: dict, elapsed_ms: int) -> RecognizedCell:
        books = tuple(sorted(
            (self._to_book(r) for r in (result.get("records") or [])),
            key=lambda b: b.x))

        orphans = []
        for h in (result.get("label_other") or []):
            orphans.append(SeenText(
                x=float(h.get("x") or 0.0),
                text=str(h.get("text") or ""),
                score=float(h.get("score") or 0.0)))
        # 未配对的种次号也是"读到了但归不到位"的文字，一样进 orphans。
        for u in (result.get("unmatched_cutter") or []):
            orphans.append(SeenText(
                x=float(u.get("x") or 0.0),
                text=str(u.get("text") or ""),
                score=float(u.get("score") or 0.0)))
        orphans.sort(key=lambda t: t.x)

        # ★ 把"读到了但没配上"的文字按 x 就近挂回那本书（2026-11-07）。
        # 不挂的话它就只是一条格级孤儿：复核页上那本书仍是"种次号读不出"，
        # 人以为引擎没看见 —— 实测真值 J000L 被读成 JOOOL，就是这样消失的。
        # **只挂进 fragments（给人看），不改 cls/cutter**，判定权仍在人手里。
        if orphans and books:
            books = self._attach_fragments(books, orphans)

        codes = [c for c in (result.get("cell_codes") or [])
                 if isinstance(c, str) and len(c) >= CELL_CODE_MIN_LEN and "-" in c]

        return RecognizedCell(
            cell_code=codes[-1] if codes else None,
            barcode_px=None,          # 由提交链路单独用条码端口量，引擎不给
            books=books,
            orphans=tuple(orphans),
            elapsed_ms=elapsed_ms,
        )

    @staticmethod
    def _attach_fragments(books, texts):
        """把每段文字挂到 x 最近的那本书的 fragments 上。

        距离超过 `ATTACH_MAX` 的不挂 —— 那是书标带之外的噪声（层板、邻格），
        硬挂上去会让人在复核页对着一段毫不相干的文字猜半天。
        """
        from .engine import config as C

        buckets = {i: [] for i in range(len(books))}
        for t in texts:
            j = min(range(len(books)), key=lambda i: abs(books[i].x - t.x))
            if abs(books[j].x - t.x) <= C.ATTACH_MAX:
                buckets[j].append(t)
        return tuple(
            replace(b, fragments=b.fragments + tuple(buckets[i]))
            if buckets[i] else b
            for i, b in enumerate(books))

    @staticmethod
    def _to_book(r: dict) -> RecognizedBook:
        frags = []
        for txt_key, at_key, conf_key in (("cls", "cls_at", "cls_score"),
                                          ("cutter", "cutter_at", "cutter_score")):
            if r.get(txt_key) and r.get(at_key) is not None:
                frags.append(SeenText(
                    x=float(r[at_key]), text=str(r[txt_key]),
                    score=float(r.get(conf_key) or 0.0)))
        for t in (r.get("title_raw") or []):
            # title_raw 的元素历史上是 (x, score, text, h) 四元组，也见过 dict，
            # 两种都兼容 —— 它是引擎内部形状，不该泄漏到业务层，所以在这里消化掉。
            if isinstance(t, (list, tuple)) and len(t) >= 3:
                frags.append(SeenText(x=float(t[0]), text=str(t[2]), score=float(t[1])))
            elif isinstance(t, dict) and t.get("text"):
                frags.append(SeenText(x=float(t.get("x") or r["x"]),
                                      text=str(t["text"]),
                                      score=float(t.get("score") or 0.0)))
        frags.sort(key=lambda f: f.x)

        return RecognizedBook(
            x=float(r["x"]),
            call_no=r.get("call_no") or None,
            cls=r.get("cls") or None,
            cutter=r.get("cutter") or None,
            cls_conf=r.get("cls_score"),
            cutter_conf=r.get("cutter_score"),
            title=(r.get("title_text") or None),
            fragments=tuple(frags),
            alternatives=tuple([*(r.get("cls_alts") or []), *(r.get("cutter_alts") or [])]),
        )


def clear_cache(data_dir: Path) -> None:
    """清掉引擎缓存（重跑同一批图时用）。"""
    d = Path(data_dir) / "cache"
    if d.exists():
        shutil.rmtree(d)
