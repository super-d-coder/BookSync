# -*- coding: utf-8 -*-
"""人工处置：确认、改号、判错架、读不出、撤销。

三条规则：
  1. **只追加**。撤销不是删记录，是再追加一条 REVOKE 指向它。
  2. 整格级动作（`obs_id` 为空）才是"这一格看完了"的凭据，列表页靠它分已处理/未处理。
  3. 改号必须给新号，否则这条处置没有信息量。
  4. **整格确认有门槛**：必须已识别完，且没有"读不全又没人给结论"的书。
     这条住在 domain，不靠界面拦（见 `confirm_cell`）。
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
        pending = self.pending_books(scan_id)
        if pending:
            raise InvalidInputError(
                f"还有 {pending} 本读不全、还没给结论（对 / 改号 / 待去架子）。"
                "先处理掉这些，再点「这一格看完了」。")
        return self._add(Action(action_id=None, scan_id=scan_id, obs_id=None,
                                type=ActionType.CONFIRM, at=now_iso(),
                                operator=operator, note=note))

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

    # ── 查询 ──

    def actions_of(self, scan_id: int) -> Sequence[Action]:
        return self.scans.actions_of_scan(scan_id)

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
