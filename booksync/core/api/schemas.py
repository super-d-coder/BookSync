# -*- coding: utf-8 -*-
"""对外契约 —— 前端能看到的全部字段名与形状，都在这一个文件里。

改接口返回字段 = 改这个文件。业务层不关心 JSON 长什么样。

约定：
  · 所有时间都是字符串 `YYYY-MM-DDTHH:MM:SS`（按字典序 = 时间序）
  · 所有 `*_url` 都是相对本站的路径，前端直接 `<img src>` 用
  · 没有值的字段一律给 `null`，不要省略 —— 前端少写一层 `?.`
"""
from typing import List, Optional

from pydantic import BaseModel, Field


# ══════════════════════════════════════════════════════════
# 公共小结构
# ══════════════════════════════════════════════════════════

class RejectReasonOut(BaseModel):
    code: str = Field(description="机器判断用：NO_BARCODE / MULTI_BARCODE / "
                                  "BARCODE_TOO_SMALL / CELL_NOT_FOUND / IMAGE_UNREADABLE")
    message: str = Field(description="给人看的整句中文，可直接显示")


class RoundOut(BaseModel):
    round_id: int
    name: str
    status: str = Field(description="open / closed")
    started_at: str
    closed_at: Optional[str] = None


class RoundListItemOut(RoundOut):
    done_cells: int = Field(description="本轮已读完的格数")
    total_cells: int = Field(description="分母：6417")


class OpenRoundIn(BaseModel):
    name: str = Field(min_length=1, max_length=50, description="轮次名，如 '2026-11 全面清点'")


# ══════════════════════════════════════════════════════════
# 扫描列表 / 详情
# ══════════════════════════════════════════════════════════

class ScanOut(BaseModel):
    scan_id: int
    cell_code: Optional[str] = Field(None, description="格位码，如 34B-5-2；打回时可能为空")
    cell_path: Optional[str] = Field(None, description="人话走位：'4 楼 · 34 架 · B 面 · 第 5 列 · 第 2 层'")
    status: str = Field(description="queued / running / done / failed / rejected / superseded")
    captured_at: str
    operator: Optional[str] = None
    elapsed_ms: Optional[int] = None

    n_readings: int = Field(0, description="读到几段文字（含没归位的碎片）")
    n_with_call_no: int = Field(0, description="其中有索书号的")
    n_complete: int = Field(0, description="索书号和种次号都有的")

    reviewed: bool = Field(False, description="已有整格级人工处置 = 人看完了")

    image_url: str = Field(description="原图，可直接给 <img src>")


class ScanListOut(BaseModel):
    items: List[ScanOut]
    total: int = Field(description="符合筛选条件的总数，用于分页")
    page: int
    page_size: int


class ReadingOut(BaseModel):
    obs_id: int
    x: float = Field(description="图片横坐标。**唯一锚点** —— 前端按它排序、定位")
    call_no: Optional[str] = Field(None, description="拼好的索书号；拼不出来给 null")
    cls: Optional[str] = None
    cutter: Optional[str] = None
    title: Optional[str] = None
    complete: bool = Field(description="cls 和 cutter 都有")
    cls_conf: Optional[float] = None
    cutter_conf: Optional[float] = None
    alternatives: List[str] = Field(default_factory=list,
                                    description="歧义候选，给前端做点选")
    orphan: bool = Field(False, description="true = 没归位的碎片，不是独立的一本书")

    action_type: Optional[str] = Field(
        None, description="这一本最近一条有效处置的类型；null = 还没人看过")


# ══════════════════════════════════════════════════════════
# 人工处置
# ══════════════════════════════════════════════════════════

class ActionOut(BaseModel):
    action_id: int
    scan_id: int
    obs_id: Optional[int] = Field(None, description="null = 整格级动作")
    type: str = Field(description="confirm / correct / wrong_shelf / unreadable / "
                                  "reshelved / revoke")
    corrected_call_no: Optional[str] = None
    operator: Optional[str] = None
    at: str
    note: Optional[str] = None
    revokes: Optional[int] = None


class ActionIn(BaseModel):
    type: str = Field(description="confirm / correct / wrong_shelf / unreadable / reshelved")
    corrected_call_no: Optional[str] = Field(None, description="correct / wrong_shelf 必填")
    operator: Optional[str] = None
    note: Optional[str] = None


class ReviewIn(BaseModel):
    """整格确认：'这一格我看完了'。"""

    operator: Optional[str] = None
    note: Optional[str] = None


class ScanDetailOut(ScanOut):
    reject_reasons: List[RejectReasonOut] = Field(default_factory=list)
    error: Optional[str] = None
    readings: List[ReadingOut] = Field(default_factory=list,
                                       description="按 x 从左到右")


# ══════════════════════════════════════════════════════════
# 提交 / 补救
# ══════════════════════════════════════════════════════════

class SubmitOut(BaseModel):
    scan_id: int
    status: str
    cell_code: Optional[str] = None
    cell_path: Optional[str] = None
    reasons: List[RejectReasonOut] = Field(default_factory=list)
    can_manual: bool = Field(False, description="true = 可以让用户手输格位码救回")


class RescueIn(BaseModel):
    cell_code: str = Field(description="格位码，如 34B-5-2。必须是系统里已有的格位")


# ══════════════════════════════════════════════════════════
# 进度 / 杂项
# ══════════════════════════════════════════════════════════

class ProgressOut(BaseModel):
    round_id: int
    round_name: str
    total_cells: int = Field(description="分母：6417")
    books_read: int = Field(0, description="读到有索书号的条数（已识别书数的分子）")
    books_total: Optional[int] = Field(None, description="馆方全类总数；未接入时是 null")
    done: int = Field(description="分子：本轮已读完的格数（同格重拍只算一格）")
    queued: int
    running: int
    rejected: int
    failed: int
    superseded: int


class HealthOut(BaseModel):
    ok: bool
    cells: int = Field(description="格位总数，应为 6417")
    engine: str
    round_id: Optional[int] = None
