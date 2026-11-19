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

    reasons: List[RejectReasonOut] = Field(
        default_factory=list,
        description="这一条为什么没算数：打回原因 / 内容重合 / **比上一次更差**。"
                    "前端必须显示 message，别写死文案 —— "
                    "2026-11-07 现场把'这次比上次差'误显示成'已被重拍取代'，"
                    "馆员会以为自己的图被别人顶掉了。")

    image_url: str = Field(description="原图，可直接给 <img src>")


class ScanListOut(BaseModel):
    items: List[ScanOut]
    total: int = Field(description="符合筛选条件的总数，用于分页")
    page: int
    page_size: int


class ManualBookIn(BaseModel):
    call_no: str = Field(default="", description="补录的索书号，如 `I247.57/Z318`；可带卷次 `(27)`。"
                          "`unknown=true` 时可以留空（放大镜看不清的书）")
    operator: Optional[str] = None
    after_obs_id: Optional[int] = Field(
        None, description="插在哪一本之后（界面当前选中的那本）。"
                          "不传 = 排到最后。漏读的书在架上有位置，"
                          "补到末尾会让核对顺序整体错位。")
    unknown: bool = Field(
        False, description="**看不清 · 标待核查**：补一本但号留空。"
                           "本数要对（漏读也算本），号由第二趟现场核查再补。"
                           "走这条时 `call_no` 必须为空 —— 有号就走正常补录。")


class ManualBookOut(BaseModel):
    obs_id: int
    call_no: str


class FragmentOut(BaseModel):
    """书标带上读到的一段原文。**只是证据，不是判据。**"""
    x: float = Field(description="这段文字在这本书裁剪图里的横坐标（同一本书内，"
                                 "相邻两块差 4~5px；用途只是让人知道谁挨着谁）")
    text: str = Field(description="原文，不做任何归一或纠正。可能是 `JOOOL` 这种"
                                 "「一看就知道是 J000L」的形近误读")
    score: float = Field(0.0, description="引擎置信度 0~1。同一本书内部可比，跨引擎不可比")


class ReadingOut(BaseModel):
    obs_id: int
    x: float = Field(description="图片横坐标。**唯一锚点** —— 前端按它排序、定位")
    call_no: Optional[str] = Field(None, description="拼好的索书号；拼不出来给 null")
    cls: Optional[str] = None
    cutter: Optional[str] = None
    volume: Optional[str] = Field(
        None, description="卷次原文，如 `(27)`、`(1)1`。**书标上那一行，不是册次。**"
                          " 只用于显示和「去架子上找哪一本」；`call_no` 不含它，"
                          "对账也不看它（两边都剥括号内容）。")
    title: Optional[str] = None
    title_catalog: Optional[str] = Field(
        None, description="按索书号从馆藏清单反查到的题名；查不到 / 一号多名给 null。"
                          "**和 `title` 可能不一样**：`title` 是识别原文，这个是书上真正印的名字。")
    title_from_catalog: bool = Field(
        False, description="true = 清单题名可以直接当书名显示。"
                           "`title_match` 为 exact / picked / picked_class 时都是 true。")
    title_match: str = Field(
        "missing",
        description="书名是怎么来的（2026-11-16 四条规则）：\n"
                    "· `exact` — 号命中（唯一题名，或「号+卷次」精确命中），**不考虑卷次**\n"
                    "· `picked` — 一号多卷但没读到卷次：用读到的书名在该号所有卷里**推举最像的一卷**\n"
                    "· `picked_class` — 缺种次号：用读到的书名在该分类号下所有号里推举\n"
                    "· `no_title` — 需要推举但**没读到书名**，不猜（`title_variants` 给出候选）\n"
                    "· `missing` — 清单里没有这个号 → 界面应显示「没查到索书号」\n"
                    "`picked*` 是**猜的**，界面要和 `exact` 区分开。")
    title_variants: List[str] = Field(
        default_factory=list,
        description="这个索书号在清单里对应**多个**题名时全部列在这里（一套书的多卷）。"
                    "`title_catalog` 为 null 但这里非空 = **号对上了，只是没读到卷次**，"
                    "界面应把候选项摆出来让人对照书标，而不是显示空白。")
    source: str = Field("ocr", description="`ocr` = 引擎读出来的；`manual` = 人补录的。"
                                        "两种都允许删除：补录的（补错了）、"
                                        "识别的（**多识别** —— 架子/缝隙/异物被当成书，"
                                        "这种读数架上根本没有，改号只会造假号）。")
    complete: bool = Field(description="cls 和 cutter 都有")
    cls_conf: Optional[float] = None
    cutter_conf: Optional[float] = None
    alternatives: List[str] = Field(default_factory=list,
                                    description="歧义候选，给前端做点选")
    orphan: bool = Field(False, description="true = 没归位的碎片，不是独立的一本书")

    outline: List[List[float]] = Field(
        default_factory=list,
        description="这本书在**原图**上的轮廓（沿分割 mask 的像素多边形，点数不固定）。"
                    "`spine` 引擎给；`real` 引擎 / 老数据是空数组 → **前端必须能降级**，"
                    "退回旧的竖线 + 经验黄框，不许直接崩。")

    fragments: List[FragmentOut] = Field(
        default_factory=list,
        description="这本书**读到的全部文字**（原文，按读到顺序）。"
                    "**不参与任何判定** —— 不进 call_no、不比对账、不判错架。"
                    "唯一用途：读不全的时候把原文摊开给人看。实测 23B-10-2 有 5 本"
                    "种次号读成 `JOOOL`（真值 `J000L`），格式规则不认就只剩分类号，"
                    "人以为系统没看见 —— 其实读到了三遍。"
                    "老数据 / 引擎给不出时是空数组，前端按「没有原文可看」降级。")

    action_type: Optional[str] = Field(
        None, description="这一本最近一条有效处置的类型；null = 还没人看过")
    corrected_call_no: Optional[str] = Field(
        None, description="人工改成过的正确索书号（最近一条有效改号）。"
                          "**界面显示与对账必须用它，不能用 call_no** —— call_no 是引擎原文，永不改。"
                          "注意：先改号再确认时 action_type 会是 confirm，这里仍然有值，"
                          "因为「改过号」这件事不会因为又点了一次确认而消失。")


# ══════════════════════════════════════════════════════════
# 人工处置
# ══════════════════════════════════════════════════════════

class ActionOut(BaseModel):
    action_id: int
    scan_id: Optional[int] = Field(None, description="null = 没拍就下的整格结论（空架）")
    cell_id: Optional[int] = Field(None, description="没拍就下结论时：属于哪一格")
    round_id: Optional[int] = Field(None, description="没拍就下结论时：属于哪一轮")
    obs_id: Optional[int] = Field(None, description="null = 整格级动作（confirm 看完 / empty 空架）")
    type: str = Field(description="confirm / correct / wrong_shelf / unreadable / "
                                  "reshelved / empty / revoke")
    corrected_call_no: Optional[str] = None
    operator: Optional[str] = None
    at: str
    note: Optional[str] = None
    revokes: Optional[int] = None


class ActionIn(BaseModel):
    type: str = Field(description="confirm / correct / wrong_shelf / unreadable / reshelved。"
                                  "**置空不在这里** —— 它只能整格级，走 POST /scans/{id}/empty")
    corrected_call_no: Optional[str] = Field(None, description="correct / wrong_shelf 必填")
    operator: Optional[str] = None
    note: Optional[str] = None


class ReviewIn(BaseModel):
    """整格确认：'这一格我看完了'。"""

    operator: Optional[str] = None
    note: Optional[str] = None


class CellSuggestionOut(BaseModel):
    """反推给的「这一格可能是别的格」建议 —— **只提示，不改数据**。

    2026-11-09 起反推降级为报警器（区间表是快照、会过期），
    只在证据很硬时才给：票率 ≥80%、有号本数 ≥5、且当前格一本都不落在本格区间。
    人点「改成 XX」才真的改（`PATCH /scans/{id}/cell`）。
    """

    cell_code: str = Field(description="反推认为的格号")
    votes: int = Field(description="有多少本书落在那个格的区间里")
    total: int = Field(description="参与投票的有号本数")
    fit_current: float = Field(description="当前格：读数落在本格区间的比例（0~1）"
                                          "。能出现在这里就说明它 ≈ 0")
    fit_suggested: Optional[float] = Field(None, description="反推格的比例")


class ScanDetailOut(ScanOut):
    # 没拍过的格也要能点进来（人要看一眼才知道这架是不是空的），
    # 所以这几个"拍摄才有"的字段在这里放宽成可空。`/scans` 列表不受影响。
    scan_id: Optional[int] = Field(None, description="null = 这一格本轮一次都没拍过")
    captured_at: Optional[str] = None
    image_url: Optional[str] = Field(None, description="null = 没有原图（没拍过）")
    status: str = Field(description="queued / running / done / failed / rejected / "
                                    "superseded / **unshot**（本轮没拍过）")

    reject_reasons: List[RejectReasonOut] = Field(default_factory=list)
    error: Optional[str] = None
    cell_empty: bool = Field(False, description="人确认过「这一格确实是空的」"
                                               "（`actions.type='empty'`，整格级；"
                                               "可以没有拍摄记录）")
    hidden_noise: int = Field(
        0, description="**没返回给你**的读数条数：无分类号、无种次号、无书名、"
                       "一个字都没读到，且轮廓上边宽 < 40px —— 判定为「不是书」"
                       "（分割在书立/缝隙上给出的细条）。数据仍在库里，只是不展示、"
                       "不进本数；界面可以用它说一句「另有 N 条已隐藏」。")
    readings: List[ReadingOut] = Field(default_factory=list,
                                       description="按 x 从左到右")

    n_deleted: int = Field(
        0, description="**被人标成「已删除」**的读数条数（`action_type='deleted'`）。"
                       "这些行**照样出现在 `readings` 里**（状态是 deleted，界面画成灰行），"
                       "但**不进 `n_readings` / 本数 / 对账 / 识别率 / 导出** —— "
                       "记录留在库里，删错了追加一条 `revoke` 就恢复。")

    cell_suggestion: Optional[CellSuggestionOut] = Field(
        None, description="反推认为这一格可能是别的格（只提示，不改数据）。"
                          "`null` = 没有异议，或证据不够硬（区间表过期那种不给）。")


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


# ══════════════════════════════════════════════════════════
# 面级对账（管理端主视图）
# ══════════════════════════════════════════════════════════

class SideOut(BaseModel):
    """一个面的概况。**面是清点的对账单位**，格只是拍摄单元。"""

    side_code: str = Field(description="如 21A（21 架 A 面）")
    floor: Optional[int] = None
    cells_total: int = Field(description="这一面有几格")
    cells_done: int = Field(description="已清点几格：有 done 的拍摄，**或人眼确认为空架**"
                                        "（没拍也算 —— 空架不需要拍摄证据）")
    cells_reviewed: int = Field(0, description="人给过整格结论（看完 / 空架）的格数。"
                                              "**跟 cells_done 不是一回事**")

    status: str = Field(description="unshot 没拍完 / partial 拍了一部分 / "
                                    "reconciled 对完账 / no_catalog 没有馆方数据")
    has_catalog: bool = Field(description="有没有馆方清单可对账")

    catalog_volumes: int = Field(0, description="馆方在馆册数（分母，不是对账键）")
    catalog_titles: int = Field(0, description="馆方在馆种数（对账键）")
    read_volumes: int = Field(0, description="读到的条数")
    read_titles: int = Field(0, description="读到的种数")
    pending: int = Field(0, description="人工标了「读不出」的条数。**不算读到也不算缺失**，"
                                        "但馆方库里对应的一本仍会出现在 missing 里 —— "
                                        "它只是给这些 missing 一个解释，别急着判丢书")

    diff: int = Field(0, description="差几种。**只有 status=reconciled 时才非 0**")


class MissingBookOut(BaseModel):
    call_no: str
    title: Optional[str] = None


class ExtraBookOut(BaseModel):
    call_no: str
    cell_code: Optional[str] = None


class SideDetailOut(SideOut):
    missing: List[MissingBookOut] = Field(default_factory=list,
                                          description="库里有、没读到。可能是漏读，也可能真丢了")
    extra: List[ExtraBookOut] = Field(default_factory=list,
                                      description="读到了、库里没有。可能是读错，也可能是未编目")


class SideListOut(BaseModel):
    round_id: int
    catalog_source: str = Field(description="分母来自哪份表。必须显示，否则数字没人敢信")
    sides: List[SideOut]
    totals: dict = Field(description="全库汇总：130 面里拍了几个、有几个能对账、共缺几种")


class SuggestItemOut(BaseModel):
    """一个候选 = 完整索书号 + 书名。**人靠书名挑，不只靠号** ——
    残号（只有分类号）的候选可能来自同分类号下几十种书，没书名没法选。"""
    call_no: str
    title: Optional[str] = None


class SuggestOut(BaseModel):
    """改号时的形近候选。只含**馆方库里真实存在**的号。"""
    call_no: str
    side_code: Optional[str] = None
    has_catalog: bool = Field(
        False, description="这一面有没有馆方清单。**空候选必须配着它读**："
                           "false = 没得比（只能手输）；true = 比过了，库里确实没有相近的号")
    candidates: List[str] = Field(default_factory=list,
                                  description="纯号列表（旧字段，旧页面在用）")
    items: List[SuggestItemOut] = Field(default_factory=list,
                                        description="带书名的候选（新页面用）")


# ══════════════════════════════════════════════════════════
# 面级网格（管理端那一屏）
# ══════════════════════════════════════════════════════════

class GridCellOut(BaseModel):
    """网格里的一格。"""

    cell_code: str = Field(description="格位码，如 34B-5-2。前端直接当 ID 用")
    col: int
    row: int
    state: str = Field(description="unshot 待拍摄 / processing 待识别 / "
                                   "pending 待处理 / processed 已处理 / error 异常")
    scan_id: Optional[int] = Field(None, description="这一格当前算数的那次拍摄；没拍过是 null")
    captured_at: Optional[str] = None
    capture_count: int = Field(0, description="本轮拍过几次（含被取代的）")
    book_count: int = Field(0, description="认出来的书数（有索书号的），不含碎片")
    done_count: int = Field(0, description="不用再管的：人确认过的 + **默认就对**的（读全、没人动）")
    pending_count: int = Field(0, description="**要人去看的**：读不全且没人处置")
    unreadable_count: int = Field(0, description="标了「读不出」的条数：人已经给了结论"
                                     "（攒到第 3 趟去架子），**不挡整格确认**，但要单独显示")
    cell_empty: bool = Field(False, description="人确认过「这格确实是空的」。"
                                              "state 仍算 processed，这一位只是让界面把"
                                              "「空格」和「看完」分开写")


class GridStatsOut(BaseModel):
    """**恒为全量**，不受 state / q 影响。否则筛选标签的计数会互相打架。"""

    cells_total: int
    cells_unshot: int
    cells_processing: int
    cells_pending: int
    cells_processed: int
    cells_error: int
    cells_empty: int = Field(0, description="其中确认过「确实是空架」的格数（cells_processed 的子集）")
    books_total: int
    books_processed: int


class GridOut(BaseModel):
    round_id: int
    side_code: str
    stats: GridStatsOut
    cells: List[GridCellOut]
    no_book: List[str] = Field(
        default_factory=list,
        description="馆方表登记为「空」的格号（**确实没有书**，不用拍）。"
                    "拍摄端把这几格标灰并跳过；空列表=这一面没有格级数据或没有空格")


class FieldCheckItemOut(BaseModel):
    obs_id: int
    scan_id: int
    x: float
    cls_raw: Optional[str] = None
    cutter_raw: Optional[str] = None
    volume_raw: Optional[str] = None
    title_raw: Optional[str] = None
    cell_code: str
    side_code: str
    action_type: Optional[str] = None
    action_id: Optional[int] = None
    corrected_call_no: Optional[str] = None


class FieldCheckListOut(BaseModel):
    round_id: int
    total: int
    pending: int
    page: int
    page_size: int
    items: List[FieldCheckItemOut]


# ══════════════════════════════════════════════════════════
# 索书号反推格号（I 类没贴条码，2026-11-05）
# ══════════════════════════════════════════════════════════

class CellGuessCandidateOut(BaseModel):
    cell_code: str
    votes: int = Field(description="有多少本书的索书号落在这个格的区间里")


class CellGuessOut(BaseModel):
    """拿一次拍摄的读数反推它属于哪个格。**结果只是建议，不自动改数据。**"""

    side_code: str
    scan_id: int
    cell_code: Optional[str] = Field(None, description="最可能的格；认不出是 null")
    current_cell_code: Optional[str] = Field(None, description="这条拍摄当前绑的格")
    agrees: bool = Field(False, description="反推结果和当前格一致吗（当前格为空时恒 False）")
    confident: bool = Field(False, description="够不够格自动认定：≥60% 命中且领先第二名 ≥3 票")
    votes: int = 0
    total: int = Field(0, description="参与投票的有号本数（残号/碎片不算）")
    candidates: List[CellGuessCandidateOut] = Field(default_factory=list,
                                                    description="按票数排序的前 3 个候选")
    cells_with_range: int = Field(0, description="这一面馆方表里区间可用的格数。"
                                                 "=0 说明这张表没有这个面（或全是 ------）")
    current_in_range: bool = Field(
        False, description="当前这一格在馆方表里有没有可用区间。"
                           "**False 时反推结果不可信** —— 分母里根本没有它，"
                           "推出来的必然是别的格；界面该说「这格没登记」而不是「更像 X」")
