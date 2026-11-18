# -*- coding: utf-8 -*-
"""业务实体 —— 数据的形状，不含任何规则。

字段与 `infrastructure/db/schema.sql` 一一对应，但**不是表的镜像**：
表里存 JSON 的地方，这里用结构化类型；表里存的派生值，这里不重复携带。

命名对照：
    cells        -> Cell
    rounds       -> Round
    scans        -> Scan
    observations -> Observation
"""
from dataclasses import dataclass
from typing import Optional, Tuple

from .enums import ActionType, RejectCode, ScanStatus
from .valobj import SeenText


@dataclass(frozen=True)
class RejectReason:
    """打回原因。code 给程序判断，message 给人看。"""

    code: RejectCode
    message: str


@dataclass(frozen=True)
class Cell:
    """一个格位 —— 最小清点单元（≈25~30 本）。

    code 形如 '34B-5-2'：34 架 · B 面 · 第 5 列 · 第 2 行。
    内部一律用 cell_id 关联，code 只用于显示和按条码查找。
    """

    cell_id: int
    code: str
    stack_no: int
    side_code: str          # 'A' / 'B'
    col_no: int
    row_no: int
    floor: Optional[int] = None

    def human_path(self) -> str:
        """给人看的走位说明 —— 馆员拿着手机找人时用这句，不是用编码。"""
        floor = f"{self.floor} 楼 · " if self.floor is not None else ""
        return (f"{floor}{self.stack_no} 架 · {self.side_code} 面 · "
                f"第 {self.col_no} 列 · 第 {self.row_no} 层")


@dataclass(frozen=True)
class Round:
    """一轮清点。同时只允许一个 open（库里有部分唯一索引保证）。"""

    round_id: int
    name: str
    status: str                     # 'open' / 'closed'
    started_at: str
    closed_at: Optional[str] = None


@dataclass(frozen=True)
class Scan:
    """一次拍摄。这张表同时是识别队列（status='queued' 的那些行）。"""

    scan_id: Optional[int]
    round_id: int
    cell_id: Optional[int]
    image_path: str                 # 相对 booksync/data 的路径
    image_sha256: str               # 引擎缓存键 + 防重复上传
    captured_at: str
    status: ScanStatus = ScanStatus.QUEUED
    cell_code: Optional[str] = None  # 条码解出的原文（可能解出了但表里没有）
    operator: Optional[str] = None
    attempts: int = 0
    reject_reasons: Tuple[RejectReason, ...] = ()
    error: Optional[str] = None
    elapsed_ms: Optional[int] = None

    manual_cell_id: Optional[int] = None
    """**人标的那个格号，永不覆盖。**

    2026-11-05 起格号以识别结果为准（`cell_id` 会被自动改），
    这一位只回答"当时人是按哪一格拍的"：用来追溯"机器认错"还是"人点错"，
    也是自动改格失败时的回退位置。
    """

    @property
    def is_rejected(self) -> bool:
        return self.status is ScanStatus.REJECTED


@dataclass(frozen=True)
class Observation:
    """一次拍摄里的一本书。只追加，永不修改。

    没有 cell_id（从 scan 推）、没有 seq（是 x 的派生，且假设"一本不漏"）。
    """

    obs_id: Optional[int]
    scan_id: int
    x: float                        # 图片横坐标，唯一锚点
    cls_raw: Optional[str] = None   # 分类号原文，不可改
    cls_conf: Optional[float] = None
    cutter_raw: Optional[str] = None
    cutter_conf: Optional[float] = None
    volume_raw: Optional[str] = None
    """卷次原文，如 `(27)`、`(1)1`。**书标上那一行，不是册次。**

    只用于展示和"去架子上找哪一本"。**不进 `call_no`、不参与对账** ——
    对账的键是「种」，两边都要剥掉括号内容（`rules.norm_callno`），
    带着它去比会按卷重复计数。
    """
    title_raw: Optional[str] = None
    source: str = "ocr"
    """`ocr` = 引擎读的；`manual` = 人补录的（漏读）。

    两种都允许删除：补录的（补错了）、识别的（**多识别** —— 架子、立书板、缝隙、
    异物被分割当成一本书，这种读数架上根本没有，改号只会凭空造出一条假记录）。
    """
    alternatives: Tuple[str, ...] = ()
    outline: Tuple[Tuple[float, float], ...] = ()
    """这本书在**原图**上的轮廓（像素坐标，沿分割 mask 的真实边缘）。

    `spine` 引擎由 mask 轮廓简化而来（通常 4~20 个点，**不保证 4 个**）；
    `real` 引擎结构上给不出 → 空元组。**前端必须能降级**，不许假设它一定在。
    界面用它把"当前这一本"照着轮廓描出来，替代以前那套 0.74/0.855 的经验值。
    """

    fragments: Tuple[SeenText, ...] = ()
    """这本书**读到的全部文字**，原文照存，含没能拼进 `cls_raw`/`cutter_raw` 的。

    为什么要有（2026-11-07，实测 23B-10-2）：一本书的种次号如果被读成 `JOOOL`
    （真值 `J000L`，OCR 把 0 认成了 O），格式规则不认它，于是这本就只剩分类号、
    界面显示"读不出种次号"。可**引擎明明读到了、还读了三次**（score 0.96~0.98）——
    人看不到，就会以为系统没看见。

    **它不参与任何自动判断**：不进 `call_no`、不参与对账、不参与错架判定。
    唯一用途是复核页摊开给人看，人一眼认出 "哦这是 J000L"，点一下走「改号」。
    引擎换实现时给不出就留空，前端必须降级成原来的样子。
    """

    @property
    def is_complete(self) -> bool:
        """分类号和种次号都在。注意：读全 ≠ 读对，后者只能靠对账发现。

        **卷次不在判据里**：只有多卷本才印那行，普通书没有它照样是完整的。
        把它算进"读全"，一格 32 本会有 30 本莫名其妙标黄。
        """
        return bool(self.cls_raw) and bool(self.cutter_raw)

    @property
    def call_no(self) -> Optional[str]:
        """`分类号/种次号`。**故意不含卷次** —— 这是对账号，馆方清单已去册次。"""
        if not self.cls_raw:
            return None
        return f"{self.cls_raw}/{self.cutter_raw}" if self.cutter_raw else self.cls_raw


@dataclass(frozen=True)
class Action:
    """一条人工处置。**只追加，永不修改**；撤销 = 再追加一条 REVOKE 指向原记录。

    `obs_id` 为空表示**整格级**动作（"这一格我看完了"）。
    这一条是判"已处理 / 未处理"的唯一依据 —— 单本改了但没整格确认，
    说明剩下没点的书还没人看。
    """

    action_id: Optional[int]
    scan_id: Optional[int]          # 没拍就下的整格结论（空架）为空
    type: ActionType
    at: str
    obs_id: Optional[int] = None
    cell_id: Optional[int] = None   # 仅 scan_id 为空时填：这条结论属于哪一格
    round_id: Optional[int] = None  # 同上：这一轮的空架结论不能串到下一轮
    corrected_call_no: Optional[str] = None   # 仅 correct / wrong_shelf 有值
    operator: Optional[str] = None
    note: Optional[str] = None
    revokes: Optional[int] = None             # 撤销哪一条

    @property
    def is_cell_level(self) -> bool:
        return self.obs_id is None
