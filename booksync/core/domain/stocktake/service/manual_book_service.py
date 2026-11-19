# -*- coding: utf-8 -*-
"""人工补录 / 删除读数。

**为什么需要它**：识别**两个方向都会错** ——
**少读**（书贴得太紧、书标被挡、分割漏掉）→ 要能补一本；
**多读**（架子、立书板、缝隙、异物被分割当成一本书）→ 要能删一条。
2026-11-16 之前这里写的是"识图只会少读不会多读"，那是错的，现场推翻了它。

两条规矩：

1. **补录 = 一条 `source='manual'` 的读数 + 一条 `correct` 处置。**
   状态显示「已改号」不是障眼法：这条号确实是人给的，不是引擎读的。
   题名照样走馆藏清单反查（`ITitleLookupPort`），查不到就先空着，界面还会再查一次。
2. **删除 = 追加一条 `deleted` 处置，记录不物理删**（2026-11-16 改）。
   补录的（补错了）、识别的（多识别）都能删，按来源白名单放行（`manual` / `ocr`），
   不认识的来源一律拒 —— 宁可删不掉，也不删错。
   删掉之后：读数仍在 `observations` 里，只是不进本数、不进清单、不进对账和识别率；
   误删再追加一条 `revoke` 就恢复（复核页按 U），谁在什么时候删的也查得到。
   `scans` 行和整格结论都不动。
"""
from typing import Optional

from ..adapter.port import IScanRepository, ITitleLookupPort
from ..model.entity import Scan, ScanStatus
from ..model.enums import ActionType
from ....types.exception import InvalidInputError, NotFoundError
from .action_service import CALL_NO_RE, ActionService
from ..model.title_text import split_call

MANUAL = "manual"
OCR = "ocr"


class ManualBookService:
    def __init__(self, scans: IScanRepository, titles: ITitleLookupPort,
                 actions: ActionService):
        self.scans = scans
        self.titles = titles
        self.actions = actions

    # ── 补录 ──

    def add(self, scan_id: int, call_no: str,
            operator: Optional[str] = None,
            after_obs_id: Optional[int] = None) -> int:
        """补一本书，返回 obs_id。状态立刻是「已改号」（因为记了一条 correct）。

        `after_obs_id` = 插在这本之后（界面当前选中的那本）；不传就排到最后。
        漏读的书在架上有真实位置，一律补到末尾会让人核对时顺序整体错位。
        """
        scan = self._require_done(scan_id)
        raw = self._normalize(call_no)
        if not CALL_NO_RE.match(raw):
            raise InvalidInputError(
                f"索书号格式不对：{raw or '（空）'}（应以类号开头，如 I247.57/Z318）")

        base, vol = split_call(raw)
        if not base:
            raise InvalidInputError("索书号解析不出来，至少要「分类号/种次号」")
        cls, _, cutter = base.partition("/")
        if not cls or not cutter:
            raise InvalidInputError("分类号和种次号都要有，例如 I247.57/Z318")

        # 题名照旧从馆藏清单反查；查不到就先空着（接口层还会再查一次）
        title = self.titles.title_of(base, vol) or ""

        obs_id = self.scans.add_observation(
            scan_id, self.scans.next_x(scan.scan_id or scan_id, after_obs_id),
            cls, cutter, vol or None, title, source=MANUAL)
        # 记一条「改号」：号是人给的，这是事实，不是伪装。
        self.actions.record(scan.scan_id or scan_id, obs_id, ActionType.CORRECT,
                            corrected_call_no=raw, operator=operator,
                            note="人工补录（识别漏读）")
        return obs_id

    def add_unknown(self, scan_id: int, operator: Optional[str] = None,
                    after_obs_id: Optional[int] = None) -> int:
        """补一本**看不清**的书：号留空，标待核查（2026-11-07 主人定的）。

        场景：复核页自由放大后仍看不清书标。**本数要对** —— 漏读也是一本，
        不补进来自数就不对；但号给不出来，硬填一个假号比不填更糟。
        所以这里只占本数，号留给第二趟现场核查的人补（那是带着平板站在
        架子前的动作，和坐在电脑前复核是完全不同的场景）。

        和 `add()` 的区别就一个：**不要求合法索书号**，cls/cutter 全空。
        其余（插入位置、`source='manual'`、可删除）完全一致。
        """
        scan = self._require_done(scan_id)
        obs_id = self.scans.add_observation(
            scan_id, self.scans.next_x(scan.scan_id or scan_id, after_obs_id),
            None, None, None, "", source=MANUAL)
        self.actions.record(scan.scan_id or scan_id, obs_id, ActionType.UNREADABLE,
                            operator=operator,
                            note="人工补录（放大镜看不清，待现场核查）")
        return obs_id

    # ── 删除 ──

    def remove(self, scan_id: int, obs_id: int,
               operator: Optional[str] = None) -> None:
        """把一条读数标成「已删除」—— **不物理删**（2026-11-16 起）。

        为什么改成软删：人可能删错。物理删掉了就查不到、也回不来；
        现在删除 = 追加一条 `deleted` 处置，读数本身留在库里，
        误删只要再追加一条 `revoke`（复核页按 U）就恢复，谁删的也查得到。

        删谁：补录的（补错了）、识别的（**多识别** —— 架子、立书板、缝隙、异物
        被分割当成一本书，架上根本没有，改号只会凭空造出一条假记录）。
        删除后：不进本数、不进清单、不进对账和识别率；`scans` 行和整格结论都不动。
        """
        scan = self._require_done(scan_id)
        src = self.scans.observation_source(obs_id)
        if src is None:
            raise NotFoundError(f"没有 obs_id={obs_id} 这条读数")
        if src not in (MANUAL, OCR):
            # 没见过的来源：宁可删不掉，也不删错
            raise InvalidInputError(
                f"这条读数的来源是「{src}」，不认识 —— 不敢删，先查是谁写进来的。")
        # 连点两下不该写两条：已经是最新一条有效处置就直接返回
        acts = self.scans.actions_of_scan(scan.scan_id or scan_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        last = None
        for a in acts:                      # 仓储按 action_id 返回，后写覆盖先写
            if a.type is not ActionType.REVOKE and a.action_id not in revoked \
                    and a.obs_id == obs_id:
                last = a
        if last is not None and last.type is ActionType.DELETED:
            return
        self.actions.record(scan.scan_id or scan_id, obs_id, ActionType.DELETED,
                            operator=operator,
                            note="多识别 / 补录有误：这条读数不成立（记录保留，可撤销）")

    # ── 内部 ──

    def _require_done(self, scan_id: int) -> Scan:
        scan = self.scans.get(scan_id)
        if scan is None:
            raise NotFoundError(f"没有 scan_id={scan_id}")
        if scan.status is not ScanStatus.DONE:
            raise InvalidInputError(
                f"这一格还没识别完（当前 {scan.status.value}），不能补录/删除")
        return scan

    @staticmethod
    def _normalize(call_no: str) -> str:
        t = str(call_no or "").strip().upper()
        t = t.replace("（", "(").replace("）", ")")
        t = t.replace(" ", "")               # I247.57 / Z318 → I247.57/Z318
        return t
