# -*- coding: utf-8 -*-
"""从「一串索书号」反推它属于哪个格 —— 结果值对象（纯数据，无逻辑依赖）。

为什么需要它
------------
I 类书架**全部没有贴一维码**（`docs/refactor/01` §F，2026-11-05 现场确认），
现有流程每格都要手输格号。馆方手里有「格级首尾索书号」表
（`3.4阅览室图书每列索书号--条形号.xlsx`，6417 格全覆盖），
所以可以"先读出一格的书，再拿号去表里找格"。

一条硬约束（离线实测，2026-11-05）
--------------------------------
**必须限定在「面」内反推。** 全馆 6417 格直接找，一个号会命中十几个格
（不同面的号段相同，比如 25A 和 25B 都有 `I247.5` 那一段），实测 0/6；
限定面内是 5/6（96%~100%，次优差 9~26 票）。馆员本来就是按面清点的，
这个约束在现成流程里成立，不是额外要求。
"""
from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class CellGuess:
    """反推结果。**没有 `cell_code` 就是"认不出"**，调用方不许拿候选硬凑。"""

    cell_code: Optional[str] = None
    votes: int = 0
    total: int = 0
    """参与投票的**有号本数**（残号、碎片不算 —— 它们本来就不该定位格）。"""

    candidates: Tuple[Tuple[str, int], ...] = ()
    """按票数从多到少的候选 `(格号, 票数)`，最多 3 个。人要从里面挑时用。"""

    @property
    def runner_votes(self) -> int:
        return self.candidates[1][1] if len(self.candidates) > 1 else 0

    @property
    def runner_up(self) -> Optional[str]:
        return self.candidates[1][0] if len(self.candidates) > 1 else None

    @property
    def confident(self) -> bool:
        """够不够格"自动认定"。

        两条都要满足：
          1. 命中最多的格吃掉 ≥60% 的有号本数 —— 少数几本读错不该带偏整格；
          2. 比第二名多 ≥3 票 —— 两个格贴在一起时，差一两票说明本来就分不清。

        `total < 3` 一律不算confident：两本书碰巧落在同一格，不能当结论。
        """
        if not self.cell_code or self.total < 3:
            return False
        return (self.votes >= self.total * 0.6
                and self.votes - self.runner_votes >= 3)

    @property
    def agree_ratio(self) -> Optional[float]:
        """命中率，给界面显示"23/24"用。没有可比的号时返回 None。"""
        return (self.votes / self.total) if self.total else None
