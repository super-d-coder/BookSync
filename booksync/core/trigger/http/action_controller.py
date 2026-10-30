# -*- coding: utf-8 -*-
"""人工处置的 HTTP 端点。

五类动作，对应复核时手上的键：
    整格确认  POST /scans/{id}/review
    整格置空  POST /scans/{id}/empty          （拍过、0 本）
    没拍置空  POST /cells/{code}/empty        （压根没拍，人眼确认空架）
    单本处置  POST /scans/{id}/observations/{obs_id}/actions
    撤销      POST /scans/{id}/actions/{action_id}/revoke
             POST /actions/{action_id}/revoke（不要求先知道 scan_id）
"""
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from ...api.schemas import ActionIn, ActionOut, ReviewIn
from ...domain.stocktake.adapter.port import (ILocationRepository,
                                              IScanRepository)
from ...domain.stocktake.model.enums import ActionType
from ...domain.stocktake.service.action_service import ActionService
from ...types.exception import InvalidInputError, NotFoundError


def _out(a) -> ActionOut:
    return ActionOut(action_id=a.action_id or 0, scan_id=a.scan_id,
                     cell_id=a.cell_id, round_id=a.round_id,
                     obs_id=a.obs_id, type=a.type.value,
                     corrected_call_no=a.corrected_call_no,
                     operator=a.operator, at=a.at, note=a.note, revokes=a.revokes)


def _require_round(scans: IScanRepository, round_id: Optional[int]) -> int:
    rnds = scans.list_rounds()
    if round_id is not None:
        if not any(r.round_id == round_id for r in rnds):
            raise HTTPException(404, f"round_id={round_id} 不存在")
        return round_id
    rnd = next((r for r in rnds if r.status == "open"), None)
    if rnd is None:
        raise HTTPException(404, "没有可用的轮次")
    return rnd.round_id


def build_router(*, actions: ActionService, scans: IScanRepository,
                 locations: ILocationRepository) -> APIRouter:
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

    @r.post("/cells/{code}/empty", response_model=ActionOut,
            summary="置空（没拍过的格）：这一格确实是空的")
    def mark_empty_cell(code: str, body: ReviewIn,
                        round_id: Optional[int] = Query(None)) -> ActionOut:
        cell = locations.cell_by_code(code.strip().upper())
        if cell is None:
            raise HTTPException(404, f"系统里没有 {code} 这一格")
        rid = _require_round(scans, round_id)
        try:
            return _out(actions.mark_empty_cell(cell.cell_id, rid,
                                                operator=body.operator,
                                                note=body.note))
        except (NotFoundError, InvalidInputError) as e:
            raise HTTPException(e.http_status, e.message)

    @r.get("/cells/{code}/actions", response_model=List[ActionOut],
           summary="这一格的全部处置（含没拍的整格结论）")
    def list_cell_actions(code: str,
                          round_id: Optional[int] = Query(None)) -> List[ActionOut]:
        cell = locations.cell_by_code(code.strip().upper())
        if cell is None:
            raise HTTPException(404, f"系统里没有 {code} 这一格")
        rid = _require_round(scans, round_id)
        return [_out(a) for a in actions.actions_of_cell(cell.cell_id, rid)]

    @r.post("/actions/{action_id}/revoke", response_model=ActionOut,
            summary="撤销某一条处置（只知道 action_id 时用；空架结论没有 scan_id）")
    def revoke_action(action_id: int, body: ReviewIn) -> ActionOut:
        try:
            return _out(actions.revoke_action(action_id,
                                              operator=body.operator, note=body.note))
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
