# -*- coding: utf-8 -*-
"""人工处置：确认、改号、判错架、读不出、置空、撤销。

五条规则：
  1. **只追加**。撤销不是删记录，是再追加一条 REVOKE 指向它。
  2. 整格级动作（`obs_id` 为空）是"这一格有结论了"的凭据，列表页靠它分已处理/未处理。
     整格级有两种结论：`confirm`（看完了，本格有书）和 `empty`（确实是空架）。
  3. 改号必须给新号，否则这条处置没有信息量。
  4. **整格确认有门槛**：必须已识别完，有书，且没有"读不全又没人给结论"的书。
     这条住在 domain，不靠界面拦（见 `confirm_cell`）。
  5. **置空也有门槛**：必须已识别完，且一本都没读到（见 `mark_empty`）。
"""
from dataclasses import replace
import re
from typing import Optional, Sequence

from ..adapter.port import IScanRepository
from ..model.entity import Action, Scan
from ..model.enums import ActionType, ScanStatus
from ....types.constants import now_iso
from ....types.exception import InvalidInputError, NotFoundError

CALL_NO_TYPES = {ActionType.CORRECT, ActionType.WRONG_SHELF}

CALL_NO_RE = re.compile(r"^[A-Z]{1,2}\d")
"""中图法索书号一定以「类号字母 + 数字」开头（I247.57、J8-43、TP311.5）。

改号只做这一条最松的校验：挡住"随手打了几个字"（`abc`、`看不清`），
不试图判断这个号在馆方库里存不存在 —— 那是对账和 /catalog/suggest 的事。
"""

FINISHED_TYPES = {ActionType.CONFIRM, ActionType.CORRECT,
                  ActionType.WRONG_SHELF, ActionType.RESHELVED,
                  ActionType.UNREADABLE}
"""给过结论的处置类型。

`unreadable` 也算给了结论（第 3 趟去架子前一次看完）——
否则一格永远绿不了，这是 10-29 晚拍板的修订。
"""


class ActionService:
    def __init__(self, scans: IScanRepository):
        self.scans = scans

    # ── 整格 ──

    def confirm_cell(self, scan_id: int, operator: Optional[str] = None,
                     note: Optional[str] = None) -> Action:
        """'这一格我看完了'。列表里的'已处理'就是看这个。

        ★ 门槛在这里，不在界面上。前端也拦一道只是为了少一次往返 ——
        任何客户端（脚本、旧页面、以后的小程序）都必须过这一关，否则
        actions 里会留下一条"看完了"，而格子里还有一堆没人给结论的书，
        界面永远显示「待处理」，人却以为已经做完了。
        """
        scan = self._require_scan(scan_id)
        if scan.status is not ScanStatus.DONE:
            raise InvalidInputError(
                f"这一格还没识别完（当前状态 {scan.status.value}），不能整格确认")
        if self.book_count(scan_id) == 0:
            # 空架和拍糊都长成"0 本"，靠"看完了"含混过去就分不出来了。
            # 2026-10-30 起：空架走 mark_empty（一条明确的事实），拍糊只能重拍。
            raise InvalidInputError(
                "这一格一本都没读到。「这一格是空的」请用置空（记下'确实是空架'）；"
                "如果是拍糊了或拍斜了，请重拍这一格。")
        pending = self.pending_books(scan_id)
        if pending:
            raise InvalidInputError(
                f"还有 {pending} 本读不全、还没给结论（对 / 改号 / 待去架子）。"
                "先处理掉这些，再点「这一格看完了」。")
        return self._add(Action(action_id=None, scan_id=scan_id, obs_id=None,
                                type=ActionType.CONFIRM, at=now_iso(),
                                operator=operator, note=note))

    def mark_empty(self, scan_id: int, operator: Optional[str] = None,
                   note: Optional[str] = None) -> Action:
        """'这一格确实是空的' —— 拍过、但一本都没读到。

        为什么单列一种处置、而不是拿「看完了」代替：
          · 空架是**关于这一格的事实**（可以拿去跟馆方登记对），不是"我没发现问题"；
          · 6417 格里 793 格登记为 `------`（当前没书），扫到这些格只能靠这条收尾；
          · 反过来，拍糊的格子也读成 0 本 —— 混进「看完了」以后，
            "确实是空" 和 "我什么都没读到" 就再也分不开了。

        门槛：识别完，且**一本都没读到**。读到了书还说空 = 把书藏起来，
        那种情况只有两条路 —— 重拍，或者逐本处置（改号 / 待去架子）。
        """
        scan = self._require_scan(scan_id)
        if scan.status is not ScanStatus.DONE:
            raise InvalidInputError(
                f"这一格还没识别完（当前状态 {scan.status.value}），不能标成空的")
        n = self.book_count(scan_id)
        if n:
            raise InvalidInputError(
                f"这一格读到了 {n} 本书，不能标成空的。"
                "如果这些书不该在这一格，请重拍；如果是读错的，请逐本改号或标「待去架子」。")
        return self._add(Action(action_id=None, scan_id=scan_id, obs_id=None,
                                type=ActionType.EMPTY, at=now_iso(),
                                operator=operator, note=note))

    def mark_empty_cell(self, cell_id: int, round_id: int,
                        operator: Optional[str] = None,
                        note: Optional[str] = None) -> Action:
        """'这一格压根不用拍，它就是空的' —— **没有拍摄记录**的空架。

        为什么需要它：空架是眼睛能直接看见的事实。原来的实现要求先拍一张
        （`scan_id NOT NULL` + 必须 done），等于逼人给空架子拍一张照。
        更糟的是"拍糊了"也读成 0 本，和真空架混成一个结论。

        门槛（三条，按顺序）：
          1. 正在识别 → 等它读完，别抢在结果前面下结论；
          2. 已经有 done 拍摄 → 走 `mark_empty`（那条能核对读数，更可信）；
          3. 已经标过空架 → 不重复追加（只追加的表里重复条目只会让审计变脏）。
        有 rejected / failed 的拍摄**不拦** —— 照片没拍成不代表架子不空，
        以人眼看到的为准。
        """
        latest = self.scans.current_scan_of_cell(round_id, cell_id)
        if latest is not None and latest.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            raise InvalidInputError("这一格还在识别，等它读完再判断是不是空的")
        if self.scans.latest_done_of_cell(round_id, cell_id) is not None:
            raise InvalidInputError(
                "这一格已经有识别结果了，请在复核页按读数处置"
                "（0 本用「这一格是空的」，读到了书就逐本处理）")

        acts = self.scans.actions_of_cell(cell_id, round_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        if any(a.type is ActionType.EMPTY and a.obs_id is None and a.scan_id is None
               and a.action_id not in revoked for a in acts):
            raise InvalidInputError("这一格已经标过空架了，不用重复标")

        return self._add(Action(action_id=None, scan_id=None, cell_id=cell_id,
                                round_id=round_id, obs_id=None,
                                type=ActionType.EMPTY, at=now_iso(),
                                operator=operator, note=note))

    def book_count(self, scan_id: int) -> int:
        """这一格读到几本书 —— 有分类号的条数。碎片不算（碎片不是书）。

        口径与 `repo.cells_of_side` 的 `n_books` 一致，两边别各写一套：
        界面显示"书 0"和"能不能置空"必须是同一个数。
        """
        return sum(1 for o in self.scans.observations_of(scan_id) if o.cls_raw)

    def pending_books(self, scan_id: int) -> int:
        """还有几本「读不全、且没人给过结论」的书。

        口径与格子五态一致（见 `query_service.cell_state`）：
          · 碎片（没有分类号）不算书，不计数
          · 读全的书算「系统默认正确」，不计数
          · 任何一条有效处置（含 unreadable）都算给了结论，不计数
        剩下的才是挡着整格变绿的那几本。
        """
        acts = self.scans.actions_of_scan(scan_id)
        revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
        done_obs = {a.obs_id for a in acts
                    if a.obs_id is not None and a.type is not ActionType.REVOKE
                    and a.action_id not in revoked}
        return sum(1 for o in self.scans.observations_of(scan_id)
                   if o.cls_raw and not o.is_complete and o.obs_id not in done_obs)

    # ── 单本 ──

    def record(self, scan_id: int, obs_id: int, type: ActionType,
               corrected_call_no: Optional[str] = None,
               operator: Optional[str] = None,
               note: Optional[str] = None) -> Action:
        self._require_scan(scan_id)
        if type is ActionType.REVOKE:
            raise InvalidInputError("撤销请用 revoke()，不要走 record()")
        if type is ActionType.EMPTY:
            raise InvalidInputError("置空是整格动作，请用 mark_empty()")
        val = (corrected_call_no or "").strip().upper()
        if type in CALL_NO_TYPES:
            if not val:
                raise InvalidInputError(f"{type.value} 必须给出正确的索书号")
            if not CALL_NO_RE.match(val):
                raise InvalidInputError(
                    f"索书号格式不对：{val}（应以类号开头，如 I247.57/Z318）")
        # obs_id 必须属于这个 scan：外键只保证"这条读数存在"，
        # 不保证"它属于这一次拍摄"。不校验的话，扫 A 的 obs 可以挂到 B 上。
        if obs_id not in {o.obs_id for o in self.scans.observations_of(scan_id)}:
            raise NotFoundError(f"scan {scan_id} 里没有 obs_id={obs_id}")
        return self._add(Action(
            action_id=None, scan_id=scan_id, obs_id=obs_id, type=type,
            corrected_call_no=(val or None),
            at=now_iso(), operator=operator, note=note))

    # ── 撤销 ──

    def revoke(self, scan_id: int, target_action_id: int,
               operator: Optional[str] = None,
               note: Optional[str] = None) -> Action:
        self._require_scan(scan_id)
        exists = [a for a in self.scans.actions_of_scan(scan_id)
                  if a.action_id == target_action_id]
        if not exists:
            raise NotFoundError(f"scan {scan_id} 里没有 action_id={target_action_id}")
        if exists[0].type is ActionType.REVOKE:
            raise InvalidInputError("不能撤销一条撤销")
        return self._add(Action(
            action_id=None, scan_id=scan_id, obs_id=exists[0].obs_id,
            type=ActionType.REVOKE, at=now_iso(), operator=operator,
            note=note, revokes=target_action_id))

    def revoke_action(self, action_id: int,
                      operator: Optional[str] = None,
                      note: Optional[str] = None) -> Action:
        """按 action_id 撤销，**不要求先知道 scan_id**。

        为什么需要：没拍就下的空架结论 `scan_id` 是空的，走不了
        `/scans/{id}/actions/{action_id}/revoke`。而"点错了要能撤"是这套
        只追加机制的唯一退路，不能因为结论没有拍摄记录就撤不了。
        """
        target = self.scans.get_action(action_id)
        if target is None:
            raise NotFoundError(f"action_id={action_id} 不存在")
        if target.type is ActionType.REVOKE:
            raise InvalidInputError("不能撤销一条撤销")
        return self._add(Action(
            action_id=None, scan_id=target.scan_id, cell_id=target.cell_id,
            round_id=target.round_id, obs_id=target.obs_id,
            type=ActionType.REVOKE, at=now_iso(), operator=operator,
            note=note, revokes=action_id))

    # ── 查询 ──

    def actions_of(self, scan_id: int) -> Sequence[Action]:
        return self.scans.actions_of_scan(scan_id)

    def actions_of_cell(self, cell_id: int,
                        round_id: Optional[int] = None) -> Sequence[Action]:
        """这一格的全部处置（含没拍的整格结论）。撤销时要用它找"有效的那条"。"""
        return self.scans.actions_of_cell(cell_id, round_id)

    def is_reviewed(self, scan_id: int) -> bool:
        return scan_id in self.scans.reviewed_scan_ids([scan_id])

    # ── 内部 ──

    def _require_scan(self, scan_id: int) -> Scan:
        scan = self.scans.get(scan_id)
        if scan is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")
        return scan

    def _add(self, action: Action) -> Action:
        new_id = self.scans.add_action(action)
        return replace(action, action_id=new_id)
