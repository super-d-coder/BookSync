# -*- coding: utf-8 -*-
"""把一次拍摄读成 observations。

这一层不碰 HTTP、不碰文件、不碰数据库细节，只负责：
    取图 → 交给识别端口 → 把结果翻译成"读数" → 让仓库落库

关于 orphans 的落法（重要）
--------------------------
引擎会说"这里有一段文字，但我不知道它属于哪本书"（实测：
`M549` 和 `JOOT.3L` 分别成立、拼不到一起）。这类文字**不能扔** ——
扔了就变成"这本书凭空消失"，对账时会误报成丢书。

但它也不该伪装成一本书。所以约定：**orphans 落成一条 cls_raw 为空、
title_raw 为那段原文的读数**。含义是"这里确有一本书，但它的索书号没读出来"。
于是 observations 的条数 = 这一格肉眼能看到的书本数，不多不少。

关于 fragments 的落法（2026-11-07 补）
------------------------------------
书**读不全**的时候，引擎往往已经把该读的都读到了，只是形状不合规则
（实测 23B-10-2：真值 `J000L`，三次重试都读成 `JOOOL`，只有 `O`/`0` 之差）。
以前这些原文只活在引擎内存里 —— `Observation` 没有这个字段，落库时直接丢掉，
界面上就是"只有分类号、种次号读不出"，人以为系统没看见。

现在**原样落库**（`fragments`），只给人看，不参与任何判定。
这条不做，同类问题的复盘就只能靠"重跑引擎 + 裁图肉眼比对"——2026-11-07
就是这么查的，花了半小时才确认"不是没读到，是没告诉人"。
"""
import logging
import os
from typing import Optional, Tuple

from ..adapter.port import (ICatalogPort, IFileStoragePort, ILocationRepository,
                            IRecognizerPort, IScanRepository)
from ..model.entity import Observation, Scan
from ..model.enums import ScanStatus
from ....types.constants import now_iso

log = logging.getLogger("booksync.reading")

AUTO_REBIND = (os.environ.get("BOOKSYNC_AUTO_REBIND") or "0").strip().lower() \
    not in ("0", "false", "no", "off")
"""读完以后要不要**自动改格**。**2026-11-09 起默认关**（新策略）。

两套策略，一个开关，随时切回：

  · `BOOKSYNC_AUTO_REBIND=0`（**默认，新策略**）—— 人选优先，反推只报警。
    区间表是**快照**、会随馆藏变化而失效，没资格自动改格号；
    而且现场每格层板下贴了条码（写着 `25A-1-2`），人低头看一眼就能选对。
    反推留着做两件事：没条码也没人选时**兜底定格**；证据很硬时在详情页给一行提示
    （见 `QueryService._suggest_cell`），人点一下才改（`PATCH /scans/{id}/cell`）。

  · `BOOKSYNC_AUTO_REBIND=1`（旧策略）—— 反推比 `fit`，反推格明显更贴合就自动改绑。
    适合**没贴条码**的馆，或者临时救急。

历史（别重复踩）：
  · 2026-11-05 定"以读数为准"—— 反推 83% 是对的，让机器改、人只看红圈。
  · 2026-11-07 上午因为"选对的格被改错"关掉；下午主人驳回："我那天就全部选错了，
    就靠程序纠正"——查库确认 scan 38/44 反推 100% 命中、人选 `fit=0.00`，改得对。
  · 2026-11-09 主人重新定：**人选优先**（层板有码可看），反推降级为提示。
    那天"全部选错"的根因是**没有参照物、格号规则有的左一有的右一**，不是人不行。

⚠ 别用"fit(当前) ≥ 0.5 就不改"：相邻格的索书号区间有重叠，人选错的格也能混到 0.62~0.85。"""

# 架号 → 主类字母。**这张表只是个兜底，主力是引擎的主类自检**
# （`spine._fix_main_class`：按读数投票纠正，实测 17B/19B/20A 全靠它救回来）。
#
# 2026-11-07 现场实测（主人拍的 4 张，每张读 18~51 本）：
#   · 17B = **G**（G898.2 / G895-64，112 段）
#   · 19B = **H**（H319.9 / Z223C，85 段）
#   · 20A = **H**（H325 / H325.9，51~57 段）—— 原表写"20 架起是 I"，是错的
# 所以 I 类起点从 20 改成 21；21~33 仍按馆方原说法（还没实测到）。
# 18 架没测，暂按 G；边界（G/H、H/I 各在哪一架）**需要馆方给准确的架位表**。
STACK_RANGE_BY_CLASS = (
    ("G", range(17, 19)),
    ("H", range(19, 21)),
    ("I", range(21, 34)),
    ("J", range(34, 66)),
)
DEFAULT_MAIN_CLASS = "J"


def main_class_for_side(stack_no: Optional[int],
                        catalog_call_nos=None) -> str:
    """这一面该按哪个主类字母读。优先级：馆方清单 > 架号段 > 默认 J。"""
    if catalog_call_nos:
        votes = {}
        for cn in catalog_call_nos:
            ch = cn[:1]
            if ch.isalpha():
                votes[ch] = votes.get(ch, 0) + 1
        if votes:
            return max(votes.items(), key=lambda kv: kv[1])[0]
    if stack_no is not None:
        for letter, rng in STACK_RANGE_BY_CLASS:
            if stack_no in rng:
                return letter
    return DEFAULT_MAIN_CLASS


class ReadingService:
    def __init__(self, files: IFileStoragePort,
                 scans: IScanRepository,
                 recognizer: IRecognizerPort,
                 locations: Optional[ILocationRepository] = None,
                 catalog: Optional[ICatalogPort] = None,
                 cell_infer=None, binder=None, library=None):
        self.files = files
        self.scans = scans
        self.recognizer = recognizer
        self.locations = locations
        self.catalog = catalog
        # 每格一张的「标准图库」（交接用）。可以是 None：没配就不同步，
        # 识别流程一个字都不受影响 —— 图库是派生目录，不是清点的一部分。
        self.library = library
        # 读完以后"以读数为准重新定格"用的两个协作者。
        # 都允许为 None：没装配时退回旧行为（人标的格号说了算），
        # 测试和离线脚本不用被迫构造它们。
        self.cell_infer = cell_infer
        self.binder = binder

    def process(self, scan_id: int) -> Scan:
        scan = self.scans.get(scan_id)
        if scan is None:
            raise LookupError(f"scan_id={scan_id} 不存在")
        if scan.status not in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            raise ValueError(f"scan_id={scan_id} 当前状态是 {scan.status.value}，不该再读")

        import time as _time
        t_wall = _time.time()
        self.scans.mark_running(scan_id, now_iso())
        try:
            image = self.files.read(scan.image_path)
            cell = self.recognizer.recognize(
                image, main_class=self._main_class_for(scan))
            observations = self._to_observations(scan_id, cell)
            self.scans.finish(scan_id, observations, cell.elapsed_ms)
            # ★ 墙钟 vs 引擎自报，必须分开记（2026-11-05）。
            # 用户说"看到几十秒"，但 elapsed_ms 只有 5~6 秒 —— 这两个数一旦
            # 对不上，就说明时间花在**引擎之外**（等锁、读图、写库、排队），
            # 那和"算法慢"是两回事，修法完全不同。不记这一条永远查不出来。
            wall_ms = int((_time.time() - t_wall) * 1000)
            if wall_ms > 12000 or cell.elapsed_ms > 12000:
                log.warning(
                    "慢识别 scan=%s 墙钟=%dms 引擎=%dms 本数=%d 差值=%dms（差值大 = 在等，不是算）",
                    scan_id, wall_ms, cell.elapsed_ms, len(observations),
                    wall_ms - cell.elapsed_ms)
        except Exception as e:                    # noqa: BLE001
            # 读不动（引擎崩了、模型没装）归 failed；"读出来是空的"不是失败，
            # 那属于正常结果，books 为空也要落 done。
            self.scans.fail(scan_id, f"{type(e).__name__}: {e}")
            raise

        got = self.scans.get(scan_id)
        if got is None:
            raise LookupError(f"scan_id={scan_id} 落库后查不到")
        # 撞车、作废都已经定案了，这时候才知道"这一格的标准照片是不是它"。
        # 放在最后一步、且不抛异常：图库是交接用的派生目录，
        # 它出问题绝不能把一次成功的识别变成 failed。
        result = self._rebind_by_content(got)
        self._sync_library(result)
        return result

    def _sync_library(self, scan) -> None:
        if self.library is None or scan is None:
            return
        try:
            self.library.sync_scan(scan)
        except Exception as e:                     # noqa: BLE001
            log.warning("图库同步失败（不影响识别）scan=%s：%s", scan.scan_id, e)

    def _rebind_by_content(self, scan: Scan) -> Scan:
        """读完以后，判断**人选的那一格站不站得住**，站不住才改。

        核心判据是 `fit`：这条拍摄读出的完整索书号，有多大比例落在
        **人选那一格**的首尾号区间里（0~1）。

          · `fit >= 0.5` → 人选和读数贴合，**不改**。哪怕反推指向别处也不改 ——
            反推 83% 准，剩下 17% 就是这么错的。
          · `fit = 0`（一本都不在区间内）且反推 confident → 人选错了，改。
          · 完整号不足 3 本 → 样本太少，退回旧的"反推 confident 就改"。

        实据（2026-11-07 查库）：
          · scan 44 人选 `25A-1-3`，`fit=0.00`；反推 `25A-3-2` **23/23 票**、
            `fit=1.00` —— 改得对。
          · scan 38 人选 `25A-1-5`，反推 `25A-1-4` **26/26 票** —— 改得对。
        主人原话："自动改格就是防止人选错，我那天就全部选错了，就靠程序纠正。"

        其余三条边界照旧：反推不 confident 不动；算出来就是当前格不动；
        目标格已有拍摄交给 `rebind_cell` 判合并还是异常。
        """
        if self.cell_infer is None or self.binder is None or scan.scan_id is None:
            return scan
        if scan.cell_id is None or self.locations is None:
            return scan
        cell = self.locations.cell_by_id(scan.cell_id)
        if cell is None:
            return scan
        side_code = f"{cell.stack_no}{cell.side_code}"
        guess = self.cell_infer.guess_for_scan(scan.scan_id, side_code)
        if not guess.confident or not guess.cell_code:
            return scan
        if guess.cell_code.upper() == (scan.cell_code or "").upper():
            return scan

        if not AUTO_REBIND:
            # 关掉时只提示，不改。看这一行就知道"这格可能拍错了"，人去现场核。
            log.warning("格号疑似不符（未改）scan=%s 当前=%s 反推=%s 命中=%d/%d 本",
                        scan.scan_id, scan.cell_code, guess.cell_code,
                        guess.votes, guess.total)
            return scan

        # ★ 人选那格和反推那格，**谁的读数贴合度高听谁的**。
        # 2026-11-07 用现场 35 条真实数据定下来的口径：
        #   · scan 1/3/9/11：fit(当前)=0.00，fit(反推)=0.91~1.00 → 改（人选错了）
        #   · scan 12：fit(当前)=1.00，fit(人选)=0.62 → 改。**注意 0.62 不是"人选对"**，
        #     相邻格的索书号区间本来就有重叠，读数有一部分会落进去。
        #   · scan 14：0.97 vs 0.80；scan 34：1.00 vs 0.85 —— 同样是当前格更贴合。
        # 所以判据不是"fit >= 0.5 就不改"（那条会让 12/14/34 留在错的格），
        # 而是 **fit(反推) 要明显高于 fit(当前) 才改**。
        RATIO_MARGIN = 0.05
        fit_cur = fit_new = None
        obs = self.scans.observations_of(scan.scan_id)
        n_full = sum(1 for o in obs if o.source == "ocr" and o.cls_raw and o.cutter_raw)
        if n_full >= 3 and scan.cell_code:
            fit_cur = self.cell_infer.fit(scan.scan_id, scan.cell_code, side_code)
            fit_new = self.cell_infer.fit(scan.scan_id, guess.cell_code, side_code)
            if fit_new <= fit_cur + RATIO_MARGIN:
                log.warning(
                    "格号与反推不一致，但当前格更贴合读数（当前 %.2f vs 反推 %.2f，%d 本），不改："
                    " scan=%s 当前=%s 反推=%s（%d/%d 票）",
                    fit_cur, fit_new, n_full, scan.scan_id, scan.cell_code,
                    guess.cell_code, guess.votes, guess.total)
                return scan

        old_code = scan.cell_code
        try:
            self.binder.rebind_cell(scan.scan_id, guess.cell_code)
            log.warning("自动定格：scan=%s %s → %s（贴合度 当前 %s vs 反推 %s，%d/%d 票）",
                        scan.scan_id, scan.cell_code, guess.cell_code,
                        "n/a" if fit_cur is None else "%.2f" % fit_cur,
                        "n/a" if fit_new is None else "%.2f" % fit_new,
                        guess.votes, guess.total)
        except Exception:                    # noqa: BLE001
            # 改不动（目标格有拍摄且内容不重合等）就保持原样：
            # 读数已经落库了，不丢；人还能在复核页手动改。
            log.warning("自动定格失败 scan=%s → %s", scan.scan_id, guess.cell_code,
                        exc_info=True)
            return scan
        # 改绑走了：原格那份标准照片已经不归它，删掉（放在 put 之前，
        # 否则新的写进去之后这里会把同名文件误删 —— 两个格号不可能同名，但顺序清楚些）
        if self.library is not None and old_code:
            try:
                self.library.drop(old_code)
            except Exception as e:                 # noqa: BLE001
                log.warning("图库删除旧格失败（不影响识别）%s：%s", old_code, e)
        return self.scans.get(scan.scan_id) or scan

    def _main_class_for(self, scan: Scan) -> str:
        """这一格所在面的主类字母。清单说了算，清单缺了按架号段，兜底 J。"""
        if self.locations is None or scan.cell_id is None:
            return DEFAULT_MAIN_CLASS
        cell = self.locations.cell_by_id(scan.cell_id)
        if cell is None:
            return DEFAULT_MAIN_CLASS
        side_code = f"{cell.stack_no}{cell.side_code}"
        cat = self.catalog.side(side_code) if self.catalog is not None else None
        return main_class_for_side(cell.stack_no,
                                   cat.call_nos if cat is not None else None)

    @staticmethod
    def _to_observations(scan_id: int, cell) -> Tuple[Observation, ...]:
        obs = [
            Observation(
                obs_id=None, scan_id=scan_id, x=b.x,
                cls_raw=b.cls, cls_conf=b.cls_conf,
                cutter_raw=b.cutter, cutter_conf=b.cutter_conf,
                volume_raw=b.volume,
                title_raw=b.title, alternatives=b.alternatives,
                # 四边形只有 spine 给得出；real 引擎这里是空元组，照原样落库
                outline=b.outline,
                # 读到的全部原文（含拼不上的），只给人看，不参与判定
                fragments=b.fragments,
            ) for b in cell.books
        ]
        for t in cell.orphans:
            obs.append(Observation(
                obs_id=None, scan_id=scan_id, x=t.x,
                cls_raw=None, cutter_raw=None, title_raw=t.text,
                fragments=(t,),
            ))
        obs.sort(key=lambda o: o.x)
        return tuple(obs)
