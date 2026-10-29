# -*- coding: utf-8 -*-
"""人工处置：确认、改号、判错架、读不出、撤销。

三条规则：
  1. **只追加**。撤销不是删记录，是再追加一条 REVOKE 指向它。
  2. 整格级动作（`obs_id` 为空）才是"这一格看完了"的凭据，列表页靠它分已处理/未处理。
  3. 改号必须给新号，否则这条处置没有信息量。
"""
from dataclasses import replace
from typing import Optional, Sequence

from ..adapter.port import IScanRepository
from ..model.entity import Action
from ..model.enums import ActionType
from ....types.constants import now_iso
from ....types.exception import InvalidInputError, NotFoundError

CALL_NO_TYPES = {ActionType.CORRECT, ActionType.WRONG_SHELF}


class ActionService:
    def __init__(self, scans: IScanRepository):
        self.scans = scans

    # ── 整格 ──

    def confirm_cell(self, scan_id: int, operator: Optional[str] = None,
                     note: Optional[str] = None) -> Action:
        """'这一格我看完了'。列表里的'已处理'就是看这个。"""
        self._require_scan(scan_id)
        return self._add(Action(action_id=None, scan_id=scan_id, obs_id=None,
                                type=ActionType.CONFIRM, at=now_iso(),
                                operator=operator, note=note))

    # ── 单本 ──

    def record(self, scan_id: int, obs_id: int, type: ActionType,
               corrected_call_no: Optional[str] = None,
               operator: Optional[str] = None,
               note: Optional[str] = None) -> Action:
        self._require_scan(scan_id)
        if type is ActionType.REVOKE:
            raise InvalidInputError("撤销请用 revoke()，不要走 record()")
        if type in CALL_NO_TYPES and not (corrected_call_no or "").strip():
            raise InvalidInputError(f"{type.value} 必须给出正确的索书号")
        return self._add(Action(
            action_id=None, scan_id=scan_id, obs_id=obs_id, type=type,
            corrected_call_no=(corrected_call_no or "").strip() or None,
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

    def _require_scan(self, scan_id: int) -> None:
        if self.scans.get(scan_id) is None:
            raise NotFoundError(f"scan_id={scan_id} 不存在")

    def _add(self, action: Action) -> Action:
        new_id = self.scans.add_action(action)
        return replace(action, action_id=new_id)
