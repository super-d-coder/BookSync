# -*- coding: utf-8 -*-
"""出站端口 —— 业务层需要外界给它什么。**只有声明，零实现。**

一条判据：这个文件里出现任何一个具体技术名词（sqlite / paddle / cv2 / zxing），
就说明边界切错了。

五个端口各自存在的理由：
    IRecognizerPort   —— 读整格的书。慢（秒级），只在后台跑
    IBarcodeReaderPort—— 只解层板码。快（亚秒），提交链路靠它当场给答复
    IFileStoragePort  —— 存图取图。按内容哈希命名，不按文件名
    ILocationRepository—— 查格位。6417 格是全集，只读
    IScanRepository   —— 拍摄记录与读数。**同时是队列**
"""
from typing import Optional, Protocol, Sequence, Tuple

from ..model.entity import (Action, Cell, Observation, RejectReason, Round, Scan)
from ..model.valobj import (BarcodeHit, CellSnapshot, RecognizedCell, SideCatalog,
                            SideReading)


class IRecognizerPort(Protocol):
    """把一张图读成一格的书。

    实现方可以慢（8~16 秒 / 张），可以吃 GPU，可以随时被换掉。
    业务层只认返回的 RecognizedCell，**不许知道它内部用了什么模型**。
    """

    def recognize(self, image: bytes, main_class: str = "J") -> RecognizedCell:
        """image 是原图字节，不是路径 —— 路径会让实现方按文件名做缓存，
        两次拍摄一旦同名就会串结果（历史事故：out/ 里躺着 7 组 raw_*）。

        main_class：这一面的主类字母（"J"/"I"…）。分类号判别的强先验 ——
        引擎靠它分「哪块是分类号、哪块是种次号」，传错整面读不出来。
        调用方从馆方清单或架号段推导（实现方不知道面的类号范围）。
        """
        ...


class IBarcodeReaderPort(Protocol):
    """只解层板上的码，**不加载任何识别模型**。

    实测：整图直接解码会漏（条码相对整图太小），必须按高度分带扫。
    这些实现细节由实现方负责，业务层只知道"给我码、给我宽度"。
    """

    def read(self, image: bytes) -> Tuple[BarcodeHit, ...]:
        """按 y 从上到下返回所有解出的码。格位码通常在最下层板上。"""
        ...


class IFileStoragePort(Protocol):
    """图片存取。按内容哈希分桶，天然去重。"""

    def save(self, content: bytes, suffix: str = ".jpg") -> str:
        """存图，返回**相对路径**（相对于数据根目录）。
        存相对路径而不是绝对路径：数据目录搬家时不用改库。"""
        ...

    def read(self, rel_path: str) -> bytes:
        ...

    def abspath(self, rel_path: str) -> str:
        """给需要真实路径的场景用（比如引擎的老接口只吃路径）。"""
        ...


class IPhotoLibraryPort(Protocol):
    """每格一张的「标准图库」（`<面>/<格号>.jpg`）—— 交接用的**派生目录**。

    不是事实来源：每张图都能从 `scans` 重算，删掉整个目录也不丢数据。
    所以实现里**不许做业务判断**（谁该是这一格的标准照片，由调用方按状态决定）。

    允许不装配（`None`）：图库没配、写失败，识别和复核都照常跑 ——
    它只影响"交接时有没有现成的图"，不影响清点本身。
    """

    def put(self, cell_code: str, image_path: str) -> str:
        """放这张图到这一格的位置（同名替换）。返回 'same'/'written'/'replaced'。"""
        ...

    def drop(self, cell_code: str) -> bool:
        """这一格不再有标准照片时删掉它。"""
        ...

    def sync_scan(self, scan, old_cell_code: Optional[str] = None) -> None:
        """按一条拍摄的最终状态同步（`done` → put；改绑走了 → drop 旧格）。"""
        ...


class ICatalogPort(Protocol):
    """馆方逐册清单（对账的分母）。

    这是**唯一的外部依赖**：没有它，系统只能记录"读到了什么"，
    回答不了"少了哪些书"。缺它的时候所有面显示"无馆方数据"，不是报错。
    """

    def side(self, side_code: str) -> Optional[SideCatalog]:
        """按面取清单（'21A'）。没这个面的数据就返回 None。"""
        ...

    def all_sides(self) -> dict:
        """{side_code: SideCatalog}。"""
        ...

    @property
    def source(self) -> str:
        """数据来源文件名，界面上要显示"分母是哪份表"，否则数字没人敢信。"""
        ...


class ICellRangePort(Protocol):
    """馆方的「格级首尾索书号」表 —— 拿一串号反查它属于哪个格。

    存在的理由（2026-11-05）：I 类书架**全部没贴一维码**，格号不能靠条码。
    这张表每格记「首本书的索书号 + 尾本书的索书号」，所以"读到一格的书"
    就能反过来定位它在哪一格。

    **必须按面取**：全馆 6417 格混在一起查，一个号会命中十几个格
    （不同面的号段相同），实测 0/6；限定面内 5/6。
    接口按面切分就是把这个约束写进契约，让调用方不可能用错。
    """

    def ranges_of_side(self, side_code: str) -> dict:
        """`'25A'` → `{'25A-2-3': ('I247.5/Z318', 'I247.55/Z905'), ...}`。

        只返回**区间可信**的格：馆方表里第 1 层写 `------`（没登记）、
        还有小数点录丢的（`I247.5` 写成 `I2475.`），后者不剔会把全馆的号
        都吃进去。剔除规则住在实现方，业务层拿到的就是可用的区间。
        """
        ...

    def blank_of_side(self, side_code: str) -> set:
        """这一面**馆方登记为空**的格号集合（表里写 `------`）。

        和"录错被剔"不是一回事：负责人 2026-11-05 现场确认过，I 类这些格
        **确实没有书**（都是每列最上面那一行）。所以拍摄端可以直接标灰、
        跳过不拍 —— 6417 格里能少拍 700 多格。
        **不许把录错的格算进来**：那种格有书，只是区间不可信，标成空会让人漏拍。
        """
        ...

    @property
    def source(self) -> str:
        """数据来源文件名（界面上要说清"认的是哪份表"）。"""
        ...


class ILocationRepository(Protocol):
    """格位查询。只读，6417 条是全集。"""

    def cell_by_code(self, code: str) -> Optional[Cell]:
        """按条码原文查。查不到就是 None —— **不许"猜一个最像的"**，
        条码只会解出表里已有的格位，查不到意味着码读错了或这格还没建档。"""
        ...

    def cell_by_id(self, cell_id: int) -> Optional[Cell]:
        """按内部编号查。列表页要把 cell_id 翻成"4 楼 · 34 架 · B 面…"。"""
        ...

    def count_cells(self) -> int:
        """进度分母。6417。"""
        ...

    def list_sides(self) -> Tuple["SideInfo", ...]:
        """全部 130 个面，按 架号+面 排序。含每面格数和楼层。

        **面是清点的对账单位** —— 馆方数据只到面，格只是拍摄单元。"""
        ...

    def side_by_code(self, side_code: str) -> Optional["SideInfo"]:
        """按 `17B` 这种码查一个面。**查不到返回 None，不抛异常。**

        为什么要单独一个方法：面详情原来走 `list_sides()` 再遍历找，
        等于每次开一面都拉全部 130 面；而且那一整段一炸，**整面账直接打不开**
        （2026-11-07 线上 `IndexError: tuple index out of range`，本地三次都复现不了）。
        精确查询把暴露面缩到一行，失败也只影响这一面。
        """
        ...


class IScanRepository(Protocol):
    """拍摄记录 + 读数。这张表同时是识别队列。"""

    # ── 轮次（暂时寄放在这里，等 round_service 长出来再搬）──

    def current_round(self) -> Optional[Round]:
        """当前 open 的那一轮。库里保证最多只有一条。"""
        ...

    def list_rounds(self) -> Tuple[Round, ...]:
        """全部轮次，新的在前。管理端左边那列就是它。"""
        ...

    def open_round(self, name: str, at: str) -> int:
        ...

    def close_round(self, round_id: int, at: str) -> None:
        """关轮。关了之后不能再往里写 scan。"""
        ...

    def delete_round(self, round_id: int) -> bool:
        """删一个**空轮次**（无拍摄、无处置）。

        有数据返回 False，不删 —— 那一轮里的拍摄/读数/改号是清点证据，
        有数据的只能「关轮」。
        """
        ...

    def done_cells(self, round_id: int) -> int:
        """本轮已读完的**格数**（同格重拍只算一格）。进度分子。"""
        ...

    def books_read(self, round_id: int) -> int:
        """本轮读到的**有索书号的条数**。顶栏'已识别书数量'的分子。"""
        ...

    # ── 拍摄 ──

    def create(self, scan: Scan) -> int:
        """插入一条拍摄记录，返回 scan_id。
        重复上传（同轮同 sha256）由 UNIQUE 约束拒绝，实现方要把它翻成业务异常。"""
        ...

    def get(self, scan_id: int) -> Optional[Scan]:
        ...

    def find_by_sha(self, round_id: int, sha256: str) -> Optional[Scan]:
        """同一轮里这张图是不是传过了。用于给出人话提示，而不是抛数据库错误。"""
        ...

    def purge_void(self, scan_id: int) -> bool:
        """删掉一条**作废且一条读数都没有**的拍摄记录。删了返回 True。

        为什么需要（2026-11-09）：`scans` 有 `UNIQUE(round_id, image_sha256)`。
        `WORSE_RETAKE` 作废的那条**读数根本没落库**（`finish()` 里提前 return），
        于是留下一行"占着 sha、什么内容都没有"的记录 —— 同一张图再传一次就会被
        "这张图已经传过了（scan_id=79）"挡住，人永远没法重试（现场实测踩到）。

        只允许删"作废 + 0 读数"的：有读数的记录是证据（哪怕已作废），不许删。
        """
        ...

    def mark_running(self, scan_id: int, at: str) -> None:
        ...

    def finish(self, scan_id: int, observations: Sequence[Observation],
               elapsed_ms: int) -> None:
        """★ 实现方必须在**同一个事务**里完成三件事：
             ① 插入全部 observations
             ② 同轮同格里旧的 done 改成 superseded
             ③ 本条改成 done
        少做第 ② 步，`idx_scans_one_done` 这个部分唯一索引会直接拒绝写入 ——
        这是数据库在替我们守"一格只有一份当前结果"，不要绕过它。"""
        ...

    def fail(self, scan_id: int, error: str) -> None:
        ...

    def reject(self, scan_id: int, reasons) -> None:
        ...

    def requeue(self, scan_id: int, cell_id: int) -> None:
        """手输格位码救回：rejected -> queued，并补上 cell_id。"""
        ...

    def supersede(self, scan_id: int, reasons: Sequence[RejectReason] = ()) -> None:
        """把一条拍摄直接作废（同格重复拍、内容一致时用）。

        留旧的那条：旧的可能已经被人复核过，新的还没人看。
        """
        ...

    def reject_conflict(self, scan_id: int,
                        reasons: Sequence[RejectReason]) -> None:
        """标成「格号有争议」，**保留 cell_id**。

        和 `reject` 的区别只有这一条：`reject` 会清空格号（图不能用，属于哪格没意义），
        冲突的图是好的，只是位置不确定 —— 清空之后面页的「异常」里就找不到它了。
        """
        ...

    def set_done(self, scan_id: int) -> None:
        """把一条 rejected 恢复成 done（读数本来就在，只是格号刚由人定下来）。

        调用方必须确认目标格没有别的 done —— 部分唯一索引会拒绝。
        """
        ...

    def field_candidates(self, round_id: int, side: Optional[str] = None) -> Tuple[dict, ...]:
        """本轮有现场核查历史的书，含有效动作事实；按阅读链排序。"""
        ...

    def observations_of(self, scan_id: int) -> Tuple[Observation, ...]:
        ...

    def add_observation(self, scan_id: int, x: float,
                        cls: Optional[str], cutter: Optional[str],
                        volume: Optional[str], title: Optional[str],
                        source: str = "manual") -> int:
        """插一条读数，返回 obs_id。**人工补录专用**（source='manual'）。"""
        ...

    def observation_source(self, obs_id: int) -> Optional[str]:
        """`ocr` / `manual`；没有这条读数返回 None。决定这条能不能删。"""
        ...

    def next_x(self, scan_id: int, after_obs_id: Optional[int] = None) -> float:
        """补录的书排在哪：给了 after_obs_id 就插在它和下一本中间，否则排最后。

        漏读的书在架上有真实位置，一律补到最后会让人核对时顺序全错。
        """
        ...

    def round_read_stats(self, round_id: int) -> dict:
        """本轮读数统计：`{'total': 总条数, 'ok': 识别正确条数}`。

        "识别正确" = 读全 且 没被人工改号 且 没标「读不出」 且 是引擎读的。
        **人工改号后 ok 会掉** —— 这是它跟 `is_complete`（只表示读全）的区别。
        """
        ...

    def done_cells_by_side(self, round_id: int) -> dict:
        """本轮每个面**拍完**了几格。一次查完，别逐面查。"""
        ...

    def reviewed_cells_by_side(self, round_id: int) -> dict:
        """本轮每个面**人点过整格确认**的有几格。

        跟 done_cells_by_side 是两个数：拍完 ≠ 看过。
        面列表要同时显示，否则"48 格都拍完了"会被当成"这一面做完了"。"""
        ...

    def cell_conclusion(self, round_id: int, cell_id: int) -> Optional[str]:
        """这一格在本轮有没有**整格结论**（`confirm` / `empty`，未被撤销）。

        改格号之前必须问一次：一条拍摄从 A 格挪到 B 格，A 格可能已经被人
        "看完"或"标成空架"—— 那条结论是针对 A 格的，拍摄一走它就悬空了。
        有结论就不许改，让人先撤销（否则会静默丢掉一个他说过的事实）。
        """
        ...

    def rebind_cell(self, scan_id: int, cell_id: int) -> None:
        """把一条拍摄改绑到另一格（识别反推和当前格不一致时用）。

        **只改 `scans.cell_id`**，不动读数、不动处置：读数本来就只挂 scan，
        处置也挂 obs/scan —— 它们跟着走是对的（书确实被读到过）。
        """
        ...

    def readings_of_side(self, round_id: int, stack_no: int,
                         side_code: str) -> Tuple[SideReading, ...]:
        """一面上所有格「本轮最新 done」的读数：[(分类号, 种次号, 格位码)]。

        一次查完，不要逐格查 —— 一面 60 格，逐格就是 60 次往返。"""
        ...

    def export_readings(self, round_id: int,
                        side_code: Optional[str] = None) -> Tuple[dict, ...]:
        """导出用的**逐本**读数：全库或一个面，一本一行，**不去重**。

        和 `readings_of_side` 的区别是用途：
          · 那个是给对账算种的（要合并复本、要人工改号后的值）；
          · 这个是给人拿去架上核对的清单 —— 复本必须留成多行，
            去掉就等于把"这一格有 3 本一样的书"改写成"有 1 本"。

        每行至少要有：面 / 格 / 列 / 行 / x / 分类号 / 种次号 / 卷次 / 书名 /
        来源（ocr|manual）/ 人工改号后的号 / 最近一条有效处置 / scan_id /
        拍摄时间 / 操作人。
        """
        ...

    def cells_of_side(self, round_id: int, stack_no: int,
                      side_code: str) -> Tuple[CellSnapshot, ...]:
        """一面上**全部格**在本轮的现状（含没拍的格）。

        管理端的网格要显示"待拍摄"，所以**不能用 done 的 scan 反推格** ——
        没拍的格在 scans 里根本不存在，join 一下就消失了。
        必须从 cells 出发 LEFT JOIN。

        实现方可以用 2~3 条查询再在内存里聚合，**不要逐格查**
        （48 格 × 每格 3 条子查询 = 144 次往返，界面会转圈）。"""
        ...

    def list_scans(self, round_id: Optional[int] = None,
                   status: Optional[str] = None,
                   limit: int = 50, offset: int = 0) -> Tuple[Tuple[Scan, ...], int]:
        """按 scan_id 倒序返回一页，同时给出符合条件的总数。
        返回 (这一页, 总数)，前端才能算分页。"""
        ...

    def stats_of_many(self, scan_ids: Sequence[int]) -> dict:
        """一次查出多个 scan 的读数统计：{scan_id: (总条数, 有索书号, 读全)}。

        列表页要"每格几本"，逐条查会打 N 次库；这个接口一次查完。"""
        ...

    def status_counts(self, round_id: int) -> dict:
        """本轮各状态各有多少条：{'done': 6, 'rejected': 4, ...}。进度条用。"""
        ...

    def latest_done_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        """这一格在本轮"当前"的那次拍摄（status='done'）。
        库里部分唯一索引保证最多一条。没有就是 None，说明这格还没拍好。"""
        ...

    def latest_scan_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        """这一格本轮最近一次拍摄，**不管什么状态**。

        存在的理由：拍完立刻跳详情页时，识别还在后台排队（status=queued），
        这时候拿 latest_done_of_cell 会得到 None → 页面显示"这格还没拍"，
        而人明明刚拍完 —— 这是个会让人怀疑系统的假象。
        """
        ...

    def current_scan_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        """这一格**现在算数**的那次拍摄。

        规则（只许有这一份实现，`cells_of_side` 的 pick 与它一致）：
          1. 最新一条还在 queued/running → 就是它（刚拍完必须显示"识别中"）
          2. 否则最新 done（重拍拍糊了不该把好结果顶掉）
          3. 一条 done 都没有才退回最新一条（rejected/failed 显示成"异常"）

        踩过的坑：`cell_now` 原来"done 优先"，于是刚拍完点复核页看到的是
        上一次的读数；`cells_of_side` 却是"新版优先"。两处口径一不一致，
        界面就会自相矛盾。
        """
        ...

    def claim_next(self, at: str) -> Optional[Scan]:
        """★ 原子领取一个 queued 任务：改成 running 并返回它。

        必须是原子的（`UPDATE ... RETURNING` 或事务内 SELECT+UPDATE），
        否则两个 worker 会领到同一条。SQLite 3.35+ 支持 RETURNING。"""
        ...

    def reclaim_stale(self, before: str) -> int:
        """把 running 且 locked_at 早于 before 的回收成 queued，返回条数。
        worker 崩了之后靠它把任务捡回来，不然就永远卡在 running。"""
        ...

    def reclaim_all_running(self) -> int:
        """把**所有** running 重置成 queued。**只许在进程启动时调**。

        为什么需要它：`reclaim_stale` 只回收 10 分钟前的（怕误抢还活着的任务），
        但断电/关窗口重启时，那条正在跑的任务是 1 分钟前的 —— 要等满 10 分钟
        才自己回来。现场看到的就是"一直卡在识别中，重拍也不动"。
        单机单 worker，进程刚起来就说明上一个 worker 已经死了，不存在
        "它还活着"的可能，所以这时全量回收是安全的。
        """
        ...

    def queue_depth(self) -> int:
        """还有多少 queued。worker 闲着时要判断要不要睡。"""
        ...

    # ── 人工处置 ──

    def add_action(self, action: Action) -> int:
        """追加一条处置，返回 action_id。"""
        ...

    def get_action(self, action_id: int) -> Optional[Action]:
        """按编号取一条处置。撤销"没拍就下的结论"时只知道 action_id。"""
        ...

    def actions_of_scan(self, scan_id: int) -> Tuple[Action, ...]:
        ...

    def actions_of_cell(self, cell_id: int,
                        round_id: Optional[int] = None) -> Tuple[Action, ...]:
        """这一格的全部处置，含 `scan_id` 为空的整格结论。

        传 round_id 时按轮过滤 —— 没拍的结论没有 scan 可推，只能靠 round_id；
        不过滤的话上一轮标的空架会串到这一轮。
        """
        ...

    def reviewed_scan_ids(self, scan_ids: Sequence[int]) -> set:
        """这一批 scan 里，哪些已经有**整格级**有效处置（= 人看完了）。
        批量查，避免列表页逐行查库。"""
        ...


class ITitleLookupPort(Protocol):
    """按索书号从馆藏清单反查题名。

    识别出来的书名经常缺字、错字（`旱越` / `嫌疑`）；索书号读全了就能查到真名。
    **查不到就返回 None** —— 调用方保留识别原文，不许拿相近的号凑一个题名出来。

    2026-11-16 起多了 `resolve()`：号不全（缺卷次 / 缺种次号）时，用**读到的书名**
    在候选里推举一个（主人的要求："必须推举出来一个"）。`title_of` 仍然保持
    "查不到就是 None"的老口径，两个方法并存。
    """

    def resolve(self, *, call_no=None, cls=None, cutter=None,
                volume=None, ocr_title=None) -> Tuple[Optional[str], str]:
        """查书名，返回 `(题名, how)`。`how` 见 `api/schemas.ReadingOut.title_match`。"""
        ...

    def title_of(self, call_no: Optional[str]) -> Optional[str]:
        """`I247.57/Z318` → `夏雪`；没有这一种、或一号多名 → None。"""
        ...

    def title_of_parts(self, cls: Optional[str], cutter: Optional[str]) -> Optional[str]:
        """分类号和种次号分开给的时候用（识别结果就是分开存的）。"""
        ...

    def variants(self, call_no: Optional[str]) -> Tuple[str, ...]:
        """这个索书号在清单里对应**多个**题名时全列出来（否则空元组）。

        存在的理由：一套多卷书只读到 `I247.59/L520`、卷次没读出来时，
        `title_of` 按规矩返回 None（不猜是哪一卷），界面就一片空白。
        这个方法不改那个规矩，只是把候选摆出来让人自己认。
        """
        ...

    def stats(self) -> dict:
        """索引规模，日志/自检用：{'titles': 13318, 'ambiguous': 1, 'sides': 26}。"""
        ...
