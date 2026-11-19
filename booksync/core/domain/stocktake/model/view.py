# -*- coding: utf-8 -*-
"""给界面用的视图结构。**不是实体，不落库**，只是"一次查询的结果长什么样"。

单独放一个文件，是为了让 entity.py 只描述"事实"，而这里描述"怎么看事实"。
将来做对账、进度，都在这里加，不动 entity。
"""
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from .entity import Action, Cell, Observation, Round, Scan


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
class CellSuggestion:
    """反推给的"这一格可能是别的格"建议 —— **只提示，不改数据**。

    2026-11-09 起反推从"纠错器"降级为"报警器"：区间表是快照会过期，
    没有资格自动改格号（`BOOKSYNC_AUTO_REBIND=1` 仍可切回自动改）。
    只在"当前格一本都不落在本格区间、而反推又很确定"时才生成，
    进详情页显示一行，人点一下才真的改（走 `PATCH /scans/{id}/cell`）。
    """

    cell_code: str
    votes: int
    total: int
    fit_current: float
    fit_suggested: Optional[float] = None

    @property
    def vote_rate(self) -> float:
        return (self.votes / self.total) if self.total else 0.0


@dataclass(frozen=True)
class ScanDetailView:
    """单格详情：那次拍摄 + 读数（按 x 从左到右）。

    `scan` 可为 None：**这一格本轮一次都没拍过**。这时页面要显示"没拍过"，
    并且允许人直接判"这格是空的"（`cell_empty=True`）—— 空架不需要拍摄证据。
    """

    scan: Optional[Scan]
    stats: ScanStats
    cell: Optional[Cell]
    readings: Tuple[Observation, ...]
    reviewed: bool = False
    action_types: Dict[int, Action] = field(default_factory=dict)
    """{obs_id: 有效处置}，只含未被撤销的。前端用来画每本书的状态。

    存整个 Action 而不是只存类型字符串：人工改号之后界面要显示"改成了哪个号"，
    只留 type 的话，刷新一次那个号就丢了（`corrected_call_no` 在 Action 上）。
    """

    corrections: Dict[int, str] = field(default_factory=dict)
    """{obs_id: 最近一次有效改号}，与 action_types **分开存**。

    为什么要分开：一个人可能先「改号」再按空格「确认这本没问题」，
    这时 action_types[obs] 的最后一条是 confirm（没有号），
    但界面显示和面级对账都**必须用他改过的那个号** ——
    否则复核白做，还会多报一条"多出 + 一条"缺失。
    """

    cell_empty: bool = False
    """人确认过"这一格确实是空的"（`actions.type='empty'`，整格级）。

    与 `reviewed` 分开：`reviewed` 只说明"有格级结论"，
    空架和"有书且看完了"是两种结论，界面要分开显示。
    """

    noise_count: int = 0
    """被隐藏的"不是书"的读数条数（详见 `model/noise.py`）。

    **数据还在库里**，只是没进 `readings`、没进 `stats`。
    界面可以用它说一句"另有 N 条无号无字的记录已隐藏"，免得人以为本数被吃掉了
    （主人 2026-11-09："静默去掉，但数据库有记录"）。
    """

    deleted: Tuple[Observation, ...] = ()
    """人工标了「已删除」的读数（`actions.type='deleted'`，2026-11-16 加）。

    与 `noise_count` 的区别：噪声是**系统自己判**的（无号无字 + 太窄），
    这个是**人判**的（多识别：架子、立书板、缝隙、异物被当成书）。
    两者都"数据留库、不进本数"，但这一种**可以撤销** —— 误删就再追加一条
    `revoke`，读数立刻回到 `readings` 里。
    没进 `readings`、没进 `stats`；界面默认不显示，要看时按需放出来。
    """

    @property
    def deleted_count(self) -> int:
        return len(self.deleted)

    cell_suggestion: Optional[CellSuggestion] = None
    """反推认为"这一格可能是别的格"。**只提示，不改数据**（见 `CellSuggestion`）。"""


@dataclass(frozen=True)
class CellRowView:
    """管理端网格里的一行。

    `state` 五态是**算出来的**，不是表里存的：拍没拍、拍得行不行、书处理完没，
    三段各占一个值。存进库就会和事实脱钩。
    """

    code: str
    col_no: int
    row_no: int
    state: str
    scan_id: Optional[int] = None
    captured_at: Optional[str] = None
    capture_count: int = 0
    book_count: int = 0
    done_count: int = 0
    pending_count: int = 0
    unreadable_count: int = 0
    cell_empty: bool = False
    """人确认过"这格确实是空的"。`state` 仍是 processed（有结论），
    这一位只是让界面把"空格"和"看完"分开写。"""


@dataclass(frozen=True)
class GridView:
    """一个面的网格：统计（全量）+ 格列表（过滤后）。"""

    round_id: int
    side_code: str
    stats: Dict[str, int]
    cells: Tuple[CellRowView, ...]


@dataclass(frozen=True)
class RoundView:
    """管理端左边那一列：轮次 + 这一轮读到几格。"""

    round: Round
    done_cells: int
    total_cells: int

    @property
    def is_open(self) -> bool:
        return self.round.status == "open"
