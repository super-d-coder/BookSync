# -*- coding: utf-8 -*-
"""人工处置的 HTTP 端点。

三个动作，对应复核时手上的三个键：
    整格确认  POST /scans/{id}/review
    单本处置  POST /scans/{id}/observations/{obs_id}/actions
    撤销      POST /scans/{id}/actions/{action_id}/revoke
"""
from typing import List

from fastapi import APIRouter, HTTPException

from ...api.schemas import ActionIn, ActionOut, ReviewIn
from ...domain.stocktake.model.enums import ActionType
from ...domain.stocktake.service.action_service import ActionService
from ...types.exception import InvalidInputError, NotFoundError


def _out(a) -> ActionOut:
    return ActionOut(action_id=a.action_id or 0, scan_id=a.scan_id, obs_id=a.obs_id,
                     type=a.type.value, corrected_call_no=a.corrected_call_no,
                     operator=a.operator, at=a.at, note=a.note, revokes=a.revokes)


def build_router(*, actions: ActionService) -> APIRouter:
    r = APIRouter(prefix="/api/v1", tags=["actions"])

    @r.post("/scans/{scan_id}/review", response_model=ActionOut,
            summary="整格确认：这一格看完了")
    def review(scan_id: int, body: ReviewIn) -> ActionOut:
        try:
            return _out(actions.confirm_cell(scan_id, operator=body.operator,
                                             note=body.note))
        except (NotFoundError, InvalidInputError) as e:
            raise HTTPException(e.http_status, e.message)

    @r.post("/scans/{scan_id}/empty", response_model=ActionOut,
            summary="置空：这一格确实是空的")
    def mark_empty(scan_id: int, body: ReviewIn) -> ActionOut:
        try:
            return _out(actions.mark_empty(scan_id, operator=body.operator,
                                           note=body.note))
        except (NotFoundError, InvalidInputError) as e:
            raise HTTPException(e.http_status, e.message)

    @r.post("/scans/{scan_id}/observations/{obs_id}/actions", response_model=ActionOut,
            summary="单本处置：对 / 改号 / 错架 / 读不出 / 已归位")
    def record(scan_id: int, obs_id: int, body: ActionIn) -> ActionOut:
        try:
            t = ActionType(body.type)
        except ValueError:
            raise HTTPException(400, f"未知的处置类型：{body.type}")
        try:
            return _out(actions.record(scan_id, obs_id, t,
                                       corrected_call_no=body.corrected_call_no,
                                       operator=body.operator, note=body.note))
        except (NotFoundError, InvalidInputError) as e:
            raise HTTPException(e.http_status, e.message)

    @r.post("/scans/{scan_id}/actions/{action_id}/revoke", response_model=ActionOut,
            summary="撤销某一条处置（追加一条 revoke，不删历史）")
    def revoke(scan_id: int, action_id: int, body: ReviewIn) -> ActionOut:
        try:
            return _out(actions.revoke(scan_id, action_id,
                                       operator=body.operator, note=body.note))
        except (NotFoundError, InvalidInputError) as e:
            raise HTTPException(e.http_status, e.message)

    @r.get("/scans/{scan_id}/actions", response_model=List[ActionOut],
           summary="这一格的全部处置记录（含撤销）")
    def list_actions(scan_id: int) -> List[ActionOut]:
        return [_out(a) for a in actions.actions_of(scan_id)]

    return r
