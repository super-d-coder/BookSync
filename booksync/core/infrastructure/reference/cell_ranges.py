# -*- coding: utf-8 -*-
"""馆方「格级首尾索书号」表 → 面内区间索引。

数据来源：`data/reference/3.4阅览室图书每列索书号--条形号.xlsx`
（负责人 2026-11-05 指定）。11 个工作表按架号分段，合计 **6417 格**，
每格记「首本书的索书号 + 尾本书的索书号」。

为什么读进内存而不入库
----------------------
和 `catalog_xlsx.py` 同一个理由：这张表一个月才变一次，6417 条读一遍
不到一秒；入库反而多一套导入/失效流程。将来数据量真大了再说。

为什么**不能**按跨度剔数据（2026-11-07 推翻旧结论）
------------------------------------------------------
旧版这里写着"剔除规则用首尾分类号跨度 < 5，剔掉 1451 格，其余是录错"。
**这条是错的，代价是真数据被扔。** 实测：全表 5854 格，按跨度 < 5 只留下 5196 格，
丢掉的 658 格里包括 `25B-10-4`（`I247.7 C531A ~ I253.7 L204`，跨度 6）——
而那一格正是主人在现场拍过的、31 本书从 I247.7 一路排到 I253.7。

中图法的类号是**层次十进制**（`A762` 属 A7、`A81` 属 A8），不同大类的号段间隔
差异极大：A 类某一格 `A41~A715` 跨度 674 是**正常**的。用"跨度"当判据从根上不成立。

现在只做两件事，**一条都不丢**：
  · 两端 `------` = 这一格没有书（登记为空，不用拍）；
  · 首字母打错的按**同面多数票**修回来（`1207.413`→`I207.413`、`l253.3`→`I253.3`）。
其余原样收下。
"""
import logging
from collections import Counter
from pathlib import Path
from typing import Dict, Optional, Tuple

from ...domain.stocktake.model.callno import cls_key

log = logging.getLogger("booksync.ranges")

MAX_CELL_SPAN = 5.0
"""**已废弃，不要再用来过滤数据**。保留常量只为兼容 import；
真正的教训见文件头「为什么不能按跨度剔数据」。"""


def _fix_typo(v: str) -> str:
    """首字母打成 `1` 或小写 `l` 的修成 `I`。

    实测依据（不是猜）：`25B` 49 格里 48 个是 `I`、`28B` 52 格里 50 个是 `I`，
    且相邻格首尾号连得上（`I561.072 → 073 → 074 → 078`）。
    `L` 类是文化/教育，没有 `L561`；`I561` 是英国文学，对得上。
    """
    if v[:1] in ("1", "l"):
        return "I" + v[1:]
    return v


def _dash(raw) -> bool:
    """这一端写的是 `------`（馆方用它表示"这一格没有书"）。"""
    s = str(raw or "").strip()
    return bool(s) and set(s) == {"-"}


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
        self._blank: Dict[str, set] = {}
        """面 → **登记为空**的格号集合（表里写 `------`）。

        负责人 2026-11-05 现场确认：I 类这些格**确实没有书**，不是"没登记"。
        所以拍摄端可以把它们标灰、并跳过 —— 少拍 793 格。
        **注意别把"录错被剔的格"混进来**：那种格是有书的，只是区间不可信，
        标成空格会让人漏拍。
        """
        self._dropped = 0

    # ── 对外 ──

    def ranges_of_side(self, side_code: str) -> Dict[str, Tuple[str, str]]:
        return dict(self._load().get(str(side_code or "").strip().upper(), {}))

    def blank_of_side(self, side_code: str) -> set:
        """这一面**馆方登记为空**的格号（没书，不用拍）。

        返回空集合有两种含义，调用方要自己分清：这一面没这份数据，或者
        这一面没有空格 —— 用 `has_data(side)` 区分。
        """
        self._load()
        return set(self._blank.get(str(side_code or "").strip().upper(), set()))

    def has_data(self, side_code: str) -> bool:
        """这一面在馆方表里到底有没有记录（有区间或有空格都算有）。"""
        self._load()
        code = str(side_code or "").strip().upper()
        return bool(self._by_side.get(code) or self._blank.get(code))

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
        for sheet in wb.sheet_names:
            for row in wb.get_sheet_by_name(sheet).to_python():
                # 一行里可能并排多组「格号 / 首号 / 尾号」
                for i in range(0, len(row) - 2, 3):
                    code = str(row[i] or "").strip().upper()
                    if "-" not in code:
                        continue
                    lo = _fix_typo(str(row[i + 1] or "").strip())
                    hi = _fix_typo(str(row[i + 2] or "").strip())
                    side = code.split("-", 1)[0]
                    # 两端都是 `------` = 这一格没有书（负责人现场看过），不用拍。
                    if _dash(lo) and _dash(hi):
                        self._blank.setdefault(side, set()).add(code)
                        continue
                    out.setdefault(side, {})[code] = (lo, hi)
        self._by_side = out
        return out
