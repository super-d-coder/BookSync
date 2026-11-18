# -*- coding: utf-8 -*-
"""识别输出的形状 —— 业务层与识别引擎之间唯一的约定。

【为什么只有这一份】
业务层不该知道世界上有 PaddleOCR、YOLO 或"整带转 90°"这些东西。
换引擎时，只要新的实现能填出 RecognizedCell，业务层一行都不用改。

【为什么要留 fragments 和 orphans】
识别必然有"读到了但拼不成索书号"的文字（实测：分类号读成 JOOT.3L、
种次号 M549 各自成立，但拼不到一起）。这类文字**不能扔** —— 扔了就变成
"这本书凭空消失"，对账时会误报成丢书。它们是人工核对时唯一的线索。

所以约定两条：
  1. 归到某本书附近的文字，进那本书的 fragments；
  2. 归不到任何书的文字，进 cells 的 orphans。
引擎可以有自己的内部分类（bands / pairing / label_other …），但**出这个门时
只允许剩下这两类**，其余一律不许泄漏。

【x 是唯一锚点】
每本书必须有 x（图片横坐标，像素）。排序、定位、和人工核对时的"从左到右第几本"
全靠它。**不要引入 seq** —— 它假设"一本不漏"，实测 31 条 vs 真值 32 本就会整条错位。
"""
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Optional, Tuple


@dataclass(frozen=True)
class SeenText:
    """引擎在某个横向位置读到的一段原文。**原样保留，不做任何解释。**

    业务层只用它做两件事：给人看、让人改正。不参与任何自动判断。
    """

    x: float
    """图片横坐标（px），这段文字的归属位置。"""

    text: str
    """引擎读到的原文。可能是 'J652.1'、'D582'，也可能是 'JOOT.3L' 这种垃圾。
    不做归一、不猜、不修 —— 修是人的事，或者是对账时按馆方库确认之后的事。"""

    score: float = 0.0
    """引擎自己的置信度，0~1。不同引擎的分数不可比，只能同引擎内比较。"""


@dataclass(frozen=True)
class RecognizedBook:
    """一本书。可能读全、可能只读到一半、可能只读到书名。"""

    x: float
    """唯一锚点。图片横坐标（px）。"""

    call_no: Optional[str] = None
    """拼好的索书号，如 'J652.1/D582'。拼不出来就是 None。
    **只用于阅读和比较，不作为主键** —— 它随时可能错、可能空。"""

    cls: Optional[str] = None
    """分类号原文，如 'J652.1'。"""

    cutter: Optional[str] = None
    """种次号原文，如 'D582'。"""

    cls_conf: Optional[float] = None
    cutter_conf: Optional[float] = None

    volume: Optional[str] = None
    """卷次原文，如 '(27)'、'(1)1'。**书标上那一行，不是册次。**

    存在的理由：同一著者的多卷本，丢了它就变成 N 个一模一样的号 ——
    实测 15 卷《剑来》会被读成 15 个 `I247.58/F425A`，复核页分不出是哪一卷、
    对账也分不出哪一本缺。馆方清单里本来就是这么写的（`J657.32/Z332 (1)`）。

    **它不进 `call_no`，也不参与任何比对**：`call_no` 是"对账号"，馆方清单
    在入库时已去册次，对账走 `rules.norm_callno` 两边都剥括号内容。卷次只是
    给人看、给"去架子上找哪一本"用的。放进来的是**原文**，不做解释 ——
    读成 `(27)` 就是 `(27)`，不换算成"第 27 卷"。"""

    title: Optional[str] = None
    """书名原文。多数不准（竖排书脊 + 作者行干扰），只作为人工核对时的辅助线索。"""

    fragments: Tuple[SeenText, ...] = ()
    """这本书附近读到的全部文字，含没能拼进 call_no 的。
    人工核对时把它摊开，人一眼就能看出"哦，种次号是 X506，只是没配上"。"""

    alternatives: Tuple[str, ...] = ()
    """歧义候选（同一位置多路读数不一致时）。给前端做点选，不自动采信。"""

    outline: Tuple[Tuple[float, float], ...] = ()
    """这本书在图上的**轮廓**（原图像素，沿 mask 真实边缘的多边形）。

    存在的理由只有一个：**复核页要把这一本框出来给人看**。
    旧引擎只能给一个 x（一根竖线），所以界面上的框是硬编码经验值，整图上会偏；
    能给出每本书真实边界的引擎，才画得出"就是这一本"。
    **点数不固定**（通常 4~20 个），界面不许假设它是 4 个。

    它是**可选的**：实现方给不出（或觉得没必要）就留空，业务层/前端必须能降级
    成"只有 x"。所以它不参与任何判断，只喂展示。"""

    @property
    def has_call_no(self) -> bool:
        return bool(self.call_no)

    @property
    def is_complete(self) -> bool:
        """分类号和种次号都在 —— 业务层判"读全了"的唯一依据。
        注意：读全了不等于读对了，后者只能靠对账发现。"""
        return bool(self.cls) and bool(self.cutter)


@dataclass(frozen=True)
class RecognizedCell:
    """一格的全部识别结果。一次拍摄 = 一个 RecognizedCell。"""

    cell_code: Optional[str] = None
    """从层板条码解出的格位码，如 '34B-5-2'。解不出就是 None（走人工手输）。"""

    barcode_px: Optional[int] = None
    """条码像素宽。用来判断"这张图够不够大"——把它当尺子，比图的长边可靠：
    换手机、换距离时会变的是长边，不是条码本身。"""

    books: Tuple[RecognizedBook, ...] = ()
    """按 x 升序（从左到右）。业务层不重新排序，直接信这个顺序。"""

    orphans: Tuple[SeenText, ...] = ()
    """读到但归不到任何一本书的文字。展示出来给人补，**不许静默丢弃**。"""

    elapsed_ms: int = 0

    @property
    def n_books(self) -> int:
        return len(self.books)

    @property
    def n_complete(self) -> int:
        return sum(1 for b in self.books if b.is_complete)

    def suspicious(self) -> Tuple[RecognizedBook, ...]:
        """读不全的书。这是"要人看"的第一类，不是错误，是待补。"""
        return tuple(b for b in self.books if not b.is_complete)

    def warnings(self) -> Tuple[str, ...]:
        """引擎自己知道不确定的地方，说人话。由各实现自行决定写什么。"""
        out = []
        if not self.cell_code:
            out.append("没读到层板条码，无法确定是哪一格")
        if self.barcode_px is not None and self.barcode_px < 200:
            out.append("条码太小（%dpx），这张图可能拍远了" % self.barcode_px)
        if self.orphans:
            out.append("有 %d 段文字没能归到书上，需人工确认" % len(self.orphans))
        # 2026-11-07 加：整格几乎读不出号时，别再让人一行行去补 —— 先说清是图的问题。
        # 实测 25A1-2（1706×1279，30 本）首趟 0/30，重试和 CLAHE 各补 0，
        # 根因是"拍远了 / 字太小 / 反光"，正解是重拍。
        n = len(self.books)
        if n >= 8 and self.n_complete < max(2, int(0.2 * n)):
            out.append("这一格 %d 本里只读出 %d 个完整索书号 —— "
                       "多半是拍远了/字太小/反光，建议重拍" % (n, self.n_complete))
        return tuple(out)


@dataclass(frozen=True)
class BarcodeHit:
    """层板上解出的一个码。

    这是整套系统里最可靠的一环：不需要模型、不需要推断、一次解码就确定"这是哪一格"。
    所以它单独成为一个端口，不跟识别混在一起 —— 提交链路要亚秒级返回，绝不能因为
    "顺手加载一下 OCR 模型"多花六秒。
    """

    text: str
    """解出的原文，如 '34B-5-2'。可能还混着 ISBN 之类的其它码，由调用方筛。"""

    width: float
    """码的像素宽度。它是唯一可靠的"图够不够清楚"的尺子 ——
    换手机、换拍摄距离时变的是图的长边，不是条码本身。"""

    x: float
    y: float
    """码的中心坐标（原图像素）。y 用来判断"哪个码在本格层板上"。"""


@dataclass(frozen=True)
class SubmitPolicy:
    """提交时的判据。**这是业务规则，不是配置**，所以住在 domain，
    由装配层决定具体数值（默认值来自实测）。

    为什么不放在配置文件里：阈值一旦住在 app 层，domain 就要反向 import app，
    分层当场破功。默认值在这里，覆盖值由外面注入。
    """

    min_barcode_px: float = 200.0
    """**只是日志阈值，不再拒收**（2026-11-16 改）。

    原来用它做"码太窄 = 字也一定看不清"的否决，标定来自试点那批**大码**
    （163px 解码失败、208px 成功，码宽 ≈ 0.129 × 本格高）。
    9 号统一换成小码后，这个比例变了（≈0.095）——同样 197px 的码，本格高从
    1527px 变成 2070px，字反而更大；再加上"书多必须退远"会把码宽压小，
    这条规则就只在误伤书多的格子（实测 167px 的图 34 本全读对）。
    现在只用来在日志里留一笔，供以后调参；不再影响收不收。"""

    require_single_code: bool = True
    """是否要求画面里恰好一个格位码。
    拍歪了会把上下两格都拍进来，两个码时无法确定这是哪一格。"""


@dataclass(frozen=True)
class SideCatalog:
    """一个面的馆方清单 —— 对账的分母。

    只到「面」（21A），不到格：馆方系统的架位号只到面，格是我们自己贴的条码。
    所以对账单位是面，格只是拍摄单元。
    """

    side_code: str
    volumes: int
    """在馆**册**数。注意这不是对账用的键 —— 我们读不出册次。"""

    call_nos: FrozenSet[str]
    """在馆索书号（已去册次）。`len()` 就是「种数」，这才是对账的键。"""

    title_of: Dict[str, str]
    """索书号 -> 题名。给缺失清单用：人拿着表能认出是哪本书。"""

    @property
    def titles(self) -> int:
        return len(self.call_nos)


@dataclass(frozen=True)
class MissingBook:
    """库里有、这次没读到。可能是漏读，也可能是真丢了 —— 到现场一眼能分清。"""

    call_no: str
    title: Optional[str] = None


@dataclass(frozen=True)
class ExtraBook:
    """这次读到了、库里没有。可能是读错了一个字符，也可能是未编目的书。"""

    call_no: str
    cell_code: Optional[str] = None


@dataclass(frozen=True)
class SideReading:
    """一面上的一条读数，**已经合并过人工处置**。

    为什么要在仓储层就把 actions 并进来
    ----------------------------------
    人工把 `R571` 改成 `B571` 之后，如果对账还拿 `cls_raw` 去比，
    结果是"B571 缺失 + R571 多出"两条假记录 —— 人白复核了一遍。
    所以对账的输入必须是"复核后的值"，而复核结果是追加在 actions 里的。

    action 为 None 表示没人看过，此时 cls/cutter 就是引擎原文。
    """

    cell_code: str
    cls: Optional[str] = None
    cutter: Optional[str] = None
    action: Optional[str] = None
    """最近一条未被撤销的处置类型：confirm / correct / unreadable / wrong_shelf。"""

    corrected: Optional[str] = None
    """人工写下的完整索书号（仅 correct / wrong_shelf 有）。它比 cls/cutter 可信。"""


@dataclass(frozen=True)
class SideReconcile:
    """一个面的对账结果。"""

    side_code: str
    has_catalog: bool
    floor: Optional[int] = None
    catalog_titles: int = 0
    catalog_volumes: int = 0
    read_titles: int = 0
    read_volumes: int = 0
    """读到的**条数**（有索书号的，已去册次）。它比种数敏感，但会被漏读污染：
    条数差 = 漏读 + 丢书，分不开；种数差基本只有真丢才出现。两个一起看。"""
    pending: int = 0
    """人工标了"读不出"的条数。**不算读到，也不算缺失 —— 它没有号，哪边都归不进去。**

    必须说清它的真实效果：这本书既然没读出号，`read_map` 里就没有它，
    馆方库里对应的那一本**仍然会出现在 missing 里**。这是"漏读"的正常表现，
    不是 bug。pending 的作用是给这个 missing 一个解释：
    "里面有 N 条是我自己标了看不清的，先别急着判丢书。"
    把它藏进读到里才是真撒谎 —— 那会让"看不清"被当成"看清了"。
    """
    cells_total: int = 0
    cells_done: int = 0
    """已清点的格数：有 done 的拍摄，**或人眼确认为空架**（没拍也算）。
    空架不需要拍摄证据 —— 逼人给空架子拍照纯属浪费，而且拍糊的 0 本
    和真空架会混成一个结论。"""
    cells_reviewed: int = 0
    """人给过整格结论（看完 / 空架）的格数。**跟 cells_done 不是一回事** ——
    拍完 48 格但一处都没复核，是 done=48 / reviewed=0。"""
    missing: Tuple[MissingBook, ...] = ()
    extra: Tuple[ExtraBook, ...] = ()

    @property
    def is_reconciled(self) -> bool:
        """这一面**清点完了**才谈得上对账。

        一格没拍的面，missing 会是"库里的全部"，看着像丢了 400 种。
        这种数字一旦显示出来，人立刻就不信这套系统了 —— 所以未清点完时
        diff 一律报 0，界面显示"未清点完"。
        """
        return self.cells_total > 0 and self.cells_done >= self.cells_total

    @property
    def diff(self) -> int:
        """差几种（正数=缺）。**只有 is_reconciled 时才有意义**。"""
        return len(self.missing) if self.is_reconciled else 0

    @property
    def status(self) -> str:
        """给界面用的四态（与 `pc.html` 的状态点一一对应）：

            unshot      一格没拍、也没确认空架
            partial     清点了但没清完
            no_catalog  清点完了，但没有馆方清单，只能记录不能对账
            reconciled  清点完了且有清单，账已经能出
        """
        if self.cells_done == 0:
            return "unshot"
        if not self.is_reconciled:
            return "partial"
        return "reconciled" if self.has_catalog else "no_catalog"


@dataclass(frozen=True)
class CellSnapshot:
    """一格在**本轮**的现状。管理端的网格就是一堆它。

    这些数字**全部现算，一个都不落库** —— 格子的五态是从"拍没拍、拍得行不行、
    书处理完没"三段推出来的派生值。存进表里就会和事实脱钩：
    人改了一本书的状态，格子的 state 却还是昨天的。

    唯一的例外是 `cell_confirmed`：它背后是一条真实的 `actions` 记录
    （obs_id 为空的 confirm），属于事实，不是派生。
    """

    cell_id: int
    code: str
    col_no: int
    row_no: int

    scan_id: Optional[int] = None
    """本轮这一格"算数"的那次拍摄。有 done 就取最新的 done，否则取最新一次任意状态。"""
    scan_status: Optional[str] = None
    captured_at: Optional[str] = None
    capture_count: int = 0
    """这一格本轮拍过几次（含被取代的）。界面上显示"重拍 3 次"。"""

    n_readings: int = 0
    """读到几段文字，含碎片。**不等于本数**。"""
    n_books: int = 0
    """拼出索书号的条数 ≈ 认出来的书。"""
    n_done: int = 0
    """不需要人再管的：人确认过的 + **默认就对**的（读全了、没人动过）。

    默认对也算 —— 这是整套系统的前提。馆员不是逐本核对，只看疑点；
    把"没人动过的完整书名"也算成待办，一格 32 本就要点 32 下，
    那这个系统没人会用。
    """
    n_pending: int = 0
    """**有问题的、还没处理的**：读不全（缺分类号或种次号）且没人处置。

    这才是馆员真正要去看的那几本。34B-5-2 是 32 本里的 4 本。
    """
    n_unreadable: int = 0
    """人标了「读不出」的条数。**不挡整格变绿** —— 10-29 晚拍板：
    标了「读不出」等于已经给了结论（攒到第 3 趟一起去架子），
    第 2 趟的"看完"不该被它挡住，否则一格永远绿不了。
    但它仍然是活：面页要单独显示，第 3 趟的清单靠它生成。"""
    cell_confirmed: bool = False
    """整格级 confirm（obs_id 为空）—— 人点过"这一格看完了"。"""
    cell_empty: bool = False
    """整格级 empty —— 人确认过"这一格确实是空的"。

    和 `cell_confirmed` **分开存**：两者都是"这一格有结论了"，
    但结论内容不同（有书看完 vs 一本书都没有）。
    界面要能分开显示，面级统计也要能数出"这一面有几个空格"。
    """


@dataclass(frozen=True)
class SideInfo:
    """一个面的静态信息（不含读数）。"""

    side_code: str          # '21A'
    stack_no: int
    side: str               # 'A' / 'B'
    floor: Optional[int]
    cells_total: int

    def human(self) -> str:
        f = f"{self.floor} 楼 · " if self.floor is not None else ""
        return f"{f}{self.stack_no} 架 · {self.side} 面"
