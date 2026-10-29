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
from typing import Optional, Tuple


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

    title: Optional[str] = None
    """书名原文。多数不准（竖排书脊 + 作者行干扰），只作为人工核对时的辅助线索。"""

    fragments: Tuple[SeenText, ...] = ()
    """这本书附近读到的全部文字，含没能拼进 call_no 的。
    人工核对时把它摊开，人一眼就能看出"哦，种次号是 X506，只是没配上"。"""

    alternatives: Tuple[str, ...] = ()
    """歧义候选（同一位置多路读数不一致时）。给前端做点选，不自动采信。"""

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
    """条码像素宽下限。实测：码宽 163px 时解码失败、208px 成功；
    码宽 ≈ 0.129 × 本格高，所以 200px 相当于"本格高 ≥ 1500px"。"""

    require_single_code: bool = True
    """是否要求画面里恰好一个格位码。
    拍歪了会把上下两格都拍进来，两个码时无法确定这是哪一格。"""
