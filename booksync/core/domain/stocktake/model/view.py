# -*- coding: utf-8 -*-
"""给界面用的视图结构。**不是实体，不落库**，只是"一次查询的结果长什么样"。

单独放一个文件，是为了让 entity.py 只描述"事实"，而这里描述"怎么看事实"。
将来做对账、进度，都在这里加，不动 entity。
"""
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from .entity import Cell, Observation, Round, Scan


@dataclass(frozen=True)
class ScanStats:
    """一次拍摄的读数概况。

    ⚠ 三个数字含义不同，界面必须分开写：
        total       读到了几段文字（含归类不了的碎片）
        with_call_no 其中有索书号的（≈ 认出来的书）
        complete    索书号和种次号都有的（≈ 读全的）
    把 total 当"这一格有几本"是错的 —— 书名碎片也被算进去了。
    """

    total: int
    with_call_no: int
    complete: int

    @property
    def without_call_no(self) -> int:
        return self.total - self.with_call_no


@dataclass(frozen=True)
class ScanView:
    """列表里的一行。"""

    scan: Scan
    stats: ScanStats
    cell: Optional[Cell] = None
    reviewed: bool = False
    """是否已经有整格级人工处置（= 人看完了）。列表的'已处理/未处理'靠它。"""


@dataclass(frozen=True)
class ScanDetailView:
    """单格详情：那次拍摄 + 读数（按 x 从左到右）。"""

    scan: Scan
    stats: ScanStats
    cell: Optional[Cell]
    readings: Tuple[Observation, ...]
    reviewed: bool = False
    action_types: Dict[int, str] = field(default_factory=dict)
    """{obs_id: 处置类型}，只含未被撤销的。前端用来画每本书的状态。"""


@dataclass(frozen=True)
class RoundView:
    """管理端左边那一列：轮次 + 这一轮读到几格。"""

    round: Round
    done_cells: int
    total_cells: int

    @property
    def is_open(self) -> bool:
        return self.round.status == "open"
