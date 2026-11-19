# -*- coding: utf-8 -*-
"""馆方逐册清单 → 面级索引。

这是**对账的分母**。没有它，系统只能记录"读到了什么"，回答不了"少了哪些"。

数据现状（2026-10-29）：
  · 手上只有 I 类（文学，20~33 架），`data/reference/4层I类在馆33547册.xlsx`
  · J 类（34 架，我们实际拍的那批）**还没拿到**
  · 架位号只到**面**（`21架A面`），不到格 —— 所以对账单位是面，不是格

为什么不进库：
每启动一次都要重新读 15MB Excel（约 2 秒），但内容一个月才变一次。
读进内存的 `frozenset` + `dict` 比查 SQLite 还快，而且省掉一次导入流程。
将来数据量真大了再考虑落表。
"""
import re
from pathlib import Path
from typing import Dict, Optional

from ...domain.stocktake.model.valobj import SideCatalog

PLACE_RE = re.compile(r"^(\d{1,3})架\s*([A-Z])面$")
CALL_NO_RE = re.compile(r"^([A-Z]{1,2}[\d.]+[A-Z]?)\s+([A-Z][\w-]*.*)$")


def normalize_call_no(raw) -> Optional[str]:
    """`I206.6 G543` -> `I206.6/G543`；`I227.1/B329 (1)` -> `I227.1/B329`。

    两件事：
    1. 空格换成斜杠 —— 识别那边出来的就是 `J652.1/D582`（斜杠），
       不统一的话同一个索书号在两边长得不一样，差集会全部误报。
    2. **去掉册次 `(1)(2)`** —— 这是对账口径的关键：我们读不出册次，
       库里 `(1)` 和 `(4)` 若保留就是两种，会被报成"缺 4 册"。
       去掉后同一种的多册合并成一条，两边都在"种"这一级比。

    代价（已知并接受）：同一种有 3 册、丢了 1 册，这个层面发现不了。
    """
    if raw is None:
        return None
    t = re.sub(r"\s+", " ", str(raw)).strip().upper()
    if not t or t in {"------", "----", "-"}:
        return None
    # 去掉册次。四种形态都要剥（2026-11-16，按全量 6045 条含册次的号逐一验过）：
    #   `(4)` 标准、`(2)2` 括号后跟数字（983 条）、`(6）` 全角括号（3 条）、
    #   `(3)1C` 括号后跟数字+字母（24 条）。剥不干净 → 清单键和识别侧对不上，
    #   对账会同时报"缺一本"和"多一本"。
    t = re.sub(r"\s*[（(]\s*\d+\s*[)）]\s*[0-9A-Z]*\s*$", "", t).strip()
    m = CALL_NO_RE.match(t)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return t.replace(" ", "/")


class XlsxCatalog:
    """ICatalogPort 的实现：从馆方导出的 xlsx 建面级索引。

    懒加载：第一次 `side()` 时才读文件。Web 服务启动不会被它拖慢。
    """

    def __init__(self, xlsx: Path):
        self.path = Path(xlsx)
        self._sides: Optional[Dict[str, SideCatalog]] = None
        self._built_from: Optional[str] = None

    # ── 对外 ──

    def side(self, side_code: str) -> Optional[SideCatalog]:
        return self._load().get(side_code.strip().upper())

    def all_sides(self) -> Dict[str, SideCatalog]:
        return dict(self._load())

    @property
    def source(self) -> str:
        return self.path.name

    # ── 内部 ──

    def _load(self) -> Dict[str, SideCatalog]:
        if self._sides is not None:
            return self._sides
        if not self.path.exists():
            self._sides = {}
            return self._sides

        from python_calamine import CalamineWorkbook

        wb = CalamineWorkbook.from_path(str(self.path))
        rows = wb.get_sheet_by_name(wb.sheet_names[0]).to_python()
        header = [str(c).strip() if c is not None else "" for c in rows[0]]
        idx = {h: i for i, h in enumerate(header)}
        if "索书号" not in idx or "架位号" not in idx:
            raise RuntimeError(
                f"{self.path.name} 缺少『索书号』或『架位号』列，"
                f"实际表头：{header[:12]}")

        i_call, i_place = idx["索书号"], idx["架位号"]
        i_title = idx.get("题名")

        acc: Dict[str, set] = {}
        titles: Dict[str, Dict[str, str]] = {}
        counts: Dict[str, int] = {}

        for r in rows[1:]:
            place = str(r[i_place] or "").strip()
            m = PLACE_RE.match(place)
            if not m:
                continue                       # 架位号空着或格式不对：这一册归不到面
            side = f"{m.group(1)}{m.group(2)}"
            call = normalize_call_no(r[i_call])
            if not call:
                continue
            acc.setdefault(side, set()).add(call)
            counts[side] = counts.get(side, 0) + 1
            if i_title is not None and i_title < len(r):
                t = str(r[i_title] or "").strip()
                if t:
                    titles.setdefault(side, {}).setdefault(call, t)

        self._sides = {
            side: SideCatalog(side_code=side, volumes=counts[side],
                              call_nos=frozenset(calls),
                              title_of=titles.get(side, {}))
            for side, calls in acc.items()
        }
        self._built_from = self.path.name
        return self._sides


def empty_catalog() -> XlsxCatalog:
    """没有任何馆方数据时的占位 —— 让上层不用判 None。"""
    return XlsxCatalog(Path("__none__"))
