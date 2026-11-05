# -*- coding: utf-8 -*-
"""馆方「格级首尾索书号」表 → 面内区间索引。

数据来源：`data/reference/3.4阅览室图书每列索书号--条形号.xlsx`
（负责人 2026-11-05 指定）。11 个工作表按架号分段，合计 **6417 格**，
每格记「首本书的索书号 + 尾本书的索书号」。

为什么读进内存而不入库
----------------------
和 `catalog_xlsx.py` 同一个理由：这张表一个月才变一次，6417 条读一遍
不到一秒；入库反而多一套导入/失效流程。将来数据量真大了再说。

为什么必须剔脏数据
------------------
馆方录入有两类错（2026-11-05 实测）：
  · 第 1 层写 `------`（没登记）—— 793 格，本来就不该参与；
  · 小数点丢掉：`I247.59` 写成 `I347.59` 或 `I2475.` 的尾号。
    后者最危险：`I2475.` 按十进制比会大于全馆任何 `I2xx.xx`，
    区间变成 [很小, 很大]，**把全馆的号都吃进去**，六个格全部推错、且推成同一个。

剔除规则用「首尾分类号跨度 < 5」：正常一格 25~30 本，跨度在小数点后 1~2 位，
差不到 1；录错的会差几百上千。这条规则在 probe 里已经跑过（剔 1451 格，
其中 793 是 `------`、其余是录错）。
"""
from pathlib import Path
from typing import Dict, Optional, Tuple

from ...domain.stocktake.model.callno import cls_key

MAX_CELL_SPAN = 5.0
"""首尾分类号的最大合理跨度。正常格 < 1，录错的 > 100。"""


def _usable(raw) -> bool:
    s = str(raw or "").strip()
    return bool(s) and set(s) != {"-"}


def _sane(lo: str, hi: str) -> bool:
    """首尾跨度是否可信。认不出来的保守放行（交给人判断，不静默丢弃）。"""
    if not (_usable(lo) and _usable(hi)):
        return False
    try:
        a, b = cls_key(lo), cls_key(hi)
        if len(a) < 2 or len(b) < 2:
            return True
        return abs(float(b[1]) - float(a[1])) < MAX_CELL_SPAN
    except Exception:                          # noqa: BLE001 - 认不出就放行
        return True


class XlsxCellRanges:
    """`ICellRangePort` 的实现：首尾索书号表 → `{面: {格: (首号, 尾号)}}`。"""

    def __init__(self, xlsx: Path):
        self.path = Path(xlsx)
        self._by_side: Optional[Dict[str, Dict[str, Tuple[str, str]]]] = None
        self._dropped = 0

    # ── 对外 ──

    def ranges_of_side(self, side_code: str) -> Dict[str, Tuple[str, str]]:
        return dict(self._load().get(str(side_code or "").strip().upper(), {}))

    @property
    def source(self) -> str:
        return self.path.name

    @property
    def stats(self) -> dict:
        """日志/自检用：{'cells': 4966, 'dropped': 1451, 'sides': 130}。"""
        self._load()
        return {"cells": sum(len(v) for v in (self._by_side or {}).values()),
                "dropped": self._dropped,
                "sides": len(self._by_side or {})}

    # ── 加载 ──

    def _load(self) -> Dict[str, Dict[str, Tuple[str, str]]]:
        if self._by_side is not None:
            return self._by_side
        out: Dict[str, Dict[str, Tuple[str, str]]] = {}
        if not self.path.is_file():
            # 没有这张表不是"启动失败"：系统照样能拍能读，只是认格要手输。
            self._by_side = out
            return out

        from python_calamine import CalamineWorkbook

        wb = CalamineWorkbook.from_path(str(self.path))
        total = dropped = 0
        for sheet in wb.sheet_names:
            for row in wb.get_sheet_by_name(sheet).to_python():
                # 一行里可能并排多组「格号 / 首号 / 尾号」
                for i in range(0, len(row) - 2, 3):
                    code = str(row[i] or "").strip().upper()
                    if "-" not in code:
                        continue
                    total += 1
                    lo = str(row[i + 1] or "").strip()
                    hi = str(row[i + 2] or "").strip()
                    if not _sane(lo, hi):
                        dropped += 1
                        continue
                    side = code.split("-", 1)[0]
                    out.setdefault(side, {})[code] = (lo, hi)
        self._by_side = out
        self._dropped = dropped
        return out
