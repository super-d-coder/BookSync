# -*- coding: utf-8 -*-
"""业务规则的单元测试 —— 不碰数据库、不碰 GPU、不启服务。

只用 `domain` 里的东西 + 一个内存假仓库。这是分层带来的唯一好处：
业务规则能在任何一台机器上跑测试，不需要装 paddle。

覆盖的是拍板过的三条硬规则：
  1. 整格确认前不能有"读不全又没人给结论"的书（HANDOFF A#10）
  2. 先改号、再点确认，改过的号不能丢（否则复核白做、对账会反着报）
  3. **空架和"看完了"是两种结论**（2026-10-30 主人：有的格子确实是空的）：
     0 本只能置空（`empty`），读到书就不许标空，也不能拿"看完了"含混过去

跑法（没有 pytest 也行）：
    python tests/test_domain_rules.py
    python -m pytest tests/test_domain_rules.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from booksync.core.domain.stocktake.model.entity import (Action, Cell, Observation,
                                                        Scan)
from booksync.core.domain.stocktake.model.enums import ActionType, ScanStatus
from booksync.core.domain.stocktake.model.valobj import CellSnapshot
from booksync.core.domain.stocktake.service.action_service import ActionService
from booksync.core.domain.stocktake.service.query_service import QueryService, cell_state
from booksync.core.types.exception import InvalidInputError, NotFoundError


class FakeScanRepo:
    """只实现这几个用例用到的端口方法。真实现是 SQLite，这里只要形状对。"""

    def __init__(self, scan=None, observations=(), cell=None):
        self._scans = [scan] if scan is not None else []
        self._obs = list(observations)
        self._actions = []
        self._cell = cell

    # IScanRepository
    def get(self, scan_id):
        for s in self._scans:
            if s.scan_id == scan_id:
                return s
        return None

    def observations_of(self, scan_id):
        return tuple(o for o in self._obs if o.scan_id == scan_id)

    def actions_of_scan(self, scan_id):
        return tuple(a for a in self._actions if a.scan_id == scan_id)

    def actions_of_cell(self, cell_id, round_id=None):
        sids = {s.scan_id for s in self._scans if s.cell_id == cell_id}
        return tuple(a for a in self._actions
                     if (a.scan_id in sids)
                     or (a.scan_id is None and a.cell_id == cell_id
                         and (round_id is None or a.round_id == round_id)))

    def get_action(self, action_id):
        for a in self._actions:
            if a.action_id == action_id:
                return a
        return None

    def latest_done_of_cell(self, round_id, cell_id):
        done = [s for s in self._scans
                if s.round_id == round_id and s.cell_id == cell_id
                and s.status is ScanStatus.DONE]
        return max(done, key=lambda s: s.scan_id) if done else None

    def current_scan_of_cell(self, round_id, cell_id):
        mine = [s for s in self._scans
                if s.round_id == round_id and s.cell_id == cell_id]
        if not mine:
            return None
        latest = max(mine, key=lambda s: s.scan_id)
        if latest.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            return latest
        done = [s for s in mine if s.status is ScanStatus.DONE]
        return max(done, key=lambda s: s.scan_id) if done else latest

    def add_action(self, action):
        new_id = len(self._actions) + 1
        self._actions.append(Action(**{**action.__dict__, "action_id": new_id}))
        return new_id

    # ILocationRepository 里 QueryService 会用到的一个
    def cell_by_id(self, cell_id):
        return self._cell if self._cell and self._cell.cell_id == cell_id else None


def _scan(status=ScanStatus.DONE, scan_id=7, cell_id=3082):
    return Scan(scan_id=scan_id, round_id=1, cell_id=cell_id,
                image_path="ab/x.jpg", image_sha256="x" * 64,
                captured_at="2026-10-30T00:00:00", status=status)


def _obs(obs_id, cls, cutter, scan_id=7):
    return Observation(obs_id=obs_id, scan_id=scan_id, x=float(obs_id),
                       cls_raw=cls, cutter_raw=cutter)


# ── 规则 1：整格确认的门槛 ────────────────────────────────────

def test_confirm_blocked_when_incomplete_book_has_no_action():
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582"),
                                 _obs(2, "I247.57", None)])      # 第二本读不全
    svc = ActionService(repo)
    try:
        svc.confirm_cell(7)
    except InvalidInputError as e:
        assert "1 本" in e.message, e.message
    else:
        raise AssertionError("读不全又没人处置时，整格确认必须被拦下")


def test_confirm_allowed_after_unreadable_is_marked():
    """标了「读不出」= 已给结论（第 3 趟去架子处理），不拦。"""
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582"),
                                 _obs(2, "I247.57", None)])
    svc = ActionService(repo)
    svc.record(7, 2, ActionType.UNREADABLE)
    act = svc.confirm_cell(7)
    assert act.type is ActionType.CONFIRM
    assert svc.pending_books(7) == 0


def test_confirm_allowed_when_everything_read_complete():
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582"),
                                 _obs(2, "I247.57", "A")])
    assert ActionService(repo).confirm_cell(7).obs_id is None


def test_orphan_fragment_does_not_block_confirm():
    """没有分类号的碎片不是书，不能挡着整格变绿（HANDOFF §6「读数 ≠ 本数」）。"""
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582"),
                                 _obs(2, None, None)])
    assert ActionService(repo).confirm_cell(7).obs_id is None


def test_confirm_blocked_when_scan_not_done():
    repo = FakeScanRepo(_scan(status=ScanStatus.RUNNING), [])
    try:
        ActionService(repo).confirm_cell(7)
    except InvalidInputError as e:
        assert "还没识别完" in e.message
    else:
        raise AssertionError("没识别完的格子不该能整格确认")


# ── 规则 2：改号不能被后来的确认覆盖 ──────────────────────────

def test_corrected_call_no_survives_a_later_confirm():
    obs = _obs(1, "J652.1", "D58")        # 种次号读错
    repo = FakeScanRepo(_scan(), [obs])
    svc = ActionService(repo)
    svc.record(7, 1, ActionType.CORRECT, corrected_call_no="J652.1/D582")
    svc.record(7, 1, ActionType.CONFIRM)  # 人又按了一次空格

    view = QueryService(repo, repo).scan_detail(7)
    assert view.action_types[1].type is ActionType.CONFIRM     # 最近一条是确认
    assert view.corrections[1] == "J652.1/D582"               # 改过的号还在


def test_revoke_drops_the_correction():
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D58")])
    svc = ActionService(repo)
    a = svc.record(7, 1, ActionType.CORRECT, corrected_call_no="J652.1/D582")
    svc.revoke(7, a.action_id)
    view = QueryService(repo, repo).scan_detail(7)
    assert 1 not in view.corrections
    assert 1 not in view.action_types


# ── 规则 3：空架（empty）与「看完了」（confirm）是两种结论 ──────

def test_empty_allowed_when_nothing_was_read():
    """架上真的没书：置空是唯一正确的收尾方式（6417 格里 793 格是这种）。"""
    act = ActionService(FakeScanRepo(_scan(), [])).mark_empty(7)
    assert act.type is ActionType.EMPTY
    assert act.obs_id is None          # 必须是整格级


def test_empty_blocked_when_books_were_read():
    """读到了书还标空 = 把书藏起来，必须拒。"""
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582")])
    try:
        ActionService(repo).mark_empty(7)
    except InvalidInputError as e:
        assert "1 本" in e.message, e.message
    else:
        raise AssertionError("读到了书不能标成空的")


def test_confirm_blocked_on_empty_cell():
    """0 本不能拿「看完了」含混过去 —— 否则空架和拍糊永远分不开。"""
    repo = FakeScanRepo(_scan(), [])
    try:
        ActionService(repo).confirm_cell(7)
    except InvalidInputError as e:
        assert "空" in e.message, e.message
    else:
        raise AssertionError("0 本的格子不该能整格确认")


def test_empty_cannot_be_recorded_as_a_book_action():
    """置空只有整格级，接口层不许把它当书级处置塞进来。"""
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582")])
    try:
        ActionService(repo).record(7, 1, ActionType.EMPTY)
    except InvalidInputError:
        pass
    else:
        raise AssertionError("置空不该能挂在某一本书上")


# ── 规则 4：空架可以没有拍摄记录（2026-10-30 主人：空格子不该逼人拍） ──

def test_empty_allowed_without_any_scan():
    """没拍过的格也能置空 —— 空架是眼睛能直接看见的事实。"""
    act = ActionService(FakeScanRepo()).mark_empty_cell(3082, 1)
    assert act.type is ActionType.EMPTY
    assert act.scan_id is None and act.cell_id == 3082 and act.round_id == 1
    assert act.obs_id is None              # 整格级


def test_empty_without_scan_blocked_while_recognizing():
    repo = FakeScanRepo(_scan(status=ScanStatus.RUNNING))
    try:
        ActionService(repo).mark_empty_cell(3082, 1)
    except InvalidInputError as e:
        assert "识别" in e.message, e.message
    else:
        raise AssertionError("还在识别的格不该能置空")


def test_empty_without_scan_blocked_after_done():
    """已经有识别结果的格必须走读数那条路（能核对 0 本），不能绕过。"""
    repo = FakeScanRepo(_scan(), [])
    try:
        ActionService(repo).mark_empty_cell(3082, 1)
    except InvalidInputError as e:
        assert "识别结果" in e.message, e.message
    else:
        raise AssertionError("有 done 拍摄时不该走'没拍置空'")


def test_empty_without_scan_not_duplicated():
    repo = FakeScanRepo()
    svc = ActionService(repo)
    svc.mark_empty_cell(3082, 1)
    try:
        svc.mark_empty_cell(3082, 1)
    except InvalidInputError as e:
        assert "已经标过" in e.message, e.message
    else:
        raise AssertionError("重复置空不该往只追加的表里再塞一条")


def test_revoke_action_without_scan():
    """空架结论没有 scan_id，撤销只能靠 action_id。"""
    repo = FakeScanRepo()
    svc = ActionService(repo)
    act = svc.mark_empty_cell(3082, 1)
    rev = svc.revoke_action(act.action_id)
    assert rev.type is ActionType.REVOKE and rev.revokes == act.action_id
    assert rev.scan_id is None and rev.cell_id == 3082 and rev.round_id == 1
    # 撤销之后这条空架不再有效
    acts = repo.actions_of_cell(3082, 1)
    revoked = {a.revokes for a in acts if a.type is ActionType.REVOKE}
    assert not any(a.type is ActionType.EMPTY and a.action_id not in revoked
                   for a in acts)


def test_cell_state_counts_scanless_empty_as_processed():
    """没拍 + 已确认空架 = 已处理；否则网格永远显示'待拍摄'。"""
    snap = CellSnapshot(cell_id=3082, code="34B-5-2", col_no=5, row_no=2,
                        cell_empty=True)
    assert cell_state(snap) == "processed"


def test_cell_state_without_scan_is_unshot():
    snap = CellSnapshot(cell_id=3082, code="34B-5-2", col_no=5, row_no=2)
    assert cell_state(snap) == "unshot"


# ── 端口边界：obs 必须属于这一条 scan ─────────────────────────

def test_record_rejects_observation_from_another_scan():
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D582")])
    try:
        ActionService(repo).record(7, 999, ActionType.CONFIRM)
    except NotFoundError:
        pass
    else:
        raise AssertionError("不属于这次拍摄的 obs_id 必须被拒")


def test_record_rejects_junk_call_no():
    """改号得像个索书号。随手打「看不清」会污染对账口径。"""
    repo = FakeScanRepo(_scan(), [_obs(1, "J652.1", "D58")])
    try:
        ActionService(repo).record(7, 1, ActionType.CORRECT, corrected_call_no="看不清")
    except InvalidInputError:
        pass
    else:
        raise AssertionError("不像索书号的串必须被拒")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✓ {fn.__name__}")
    print(f"OK · {len(fns)} 条业务规则通过")
