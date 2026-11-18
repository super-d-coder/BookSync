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

    def cell_conclusion(self, round_id, cell_id):
        """这一格有没有整格结论（confirm/empty，未被撤销）。"""
        live = {a.action_id for a in self._actions
                if a.type in (ActionType.CONFIRM, ActionType.EMPTY)}
        revoked = {a.revokes for a in self._actions if a.type is ActionType.REVOKE}
        sids = {s.scan_id for s in self._scans
                if s.cell_id == cell_id and s.round_id == round_id}
        for a in self._actions:
            if a.action_id not in live or a.action_id in revoked:
                continue
            if a.scan_id is not None and a.scan_id in sids:
                return a.type.value
        return None

    def rebind_cell(self, scan_id, cell_id):
        s = self.get(scan_id)
        self._scans[self._scans.index(s)] = Scan(**{**s.__dict__, "cell_id": cell_id})

    def _swap(self, scan_id, **kw):
        s = self.get(scan_id)
        self._scans[self._scans.index(s)] = Scan(**{**s.__dict__, **kw})

    def supersede(self, scan_id, reasons=()):
        self._swap(scan_id, status=ScanStatus.SUPERSEDED,
                   reject_reasons=tuple(reasons))

    def reject_conflict(self, scan_id, reasons):
        self._swap(scan_id, status=ScanStatus.REJECTED,
                   reject_reasons=tuple(reasons))

    def set_done(self, scan_id):
        self._swap(scan_id, status=ScanStatus.DONE, reject_reasons=())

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


# ── 索书号排序（2026-11-05，给"用首尾区间反推格号"打地基）─────────────
# 这一组不是可有可无的：项目里原本有两个 sort_key 都用 int 比类号，
# 在真值序列上把 3 处判成违例、其中 2 处是误报。反推格号完全依赖这个比较，
# 错了不会报错、只会把书算到隔壁格，所以必须钉死。

def test_callno_cls_is_decimal_hierarchy_not_string():
    """`I247.5 < I247.57 < I247.6` —— 中图法是层次十进制，不是按整数、也不是按字符串。"""
    from booksync.core.domain.stocktake.model.callno import call_key
    a, b, c = call_key("I247.5/Z1"), call_key("I247.57/Z1"), call_key("I247.6/Z1")
    assert a < b < c, f"层次十进制排错了：I247.5 < I247.57 < I247.6 不成立"
    # 反面：按 int 比会得到 2475 < 24757 < 2476（最后一对是反的），
    # 按字符串比会得到 "247.57" < "247.5"（也是反的）
    assert not (call_key("I247.6/Z1") < call_key("I247.57/Z1"))


def test_callno_cutter_order():
    """种次号：字母前缀整体比 → 数字按整数 → 后缀按字符串。`Z318 < Z873B < Z905`。"""
    from booksync.core.domain.stocktake.model.callno import call_key
    assert call_key("I247.57/Z318") < call_key("I247.57/Z873B") < call_key("I247.57/Z905")
    # 字母前缀是两个字符时不能被拆开（馆方表里真有 `JB22-2`）
    assert call_key("I247.58/JB22-2") < call_key("I247.58/JC1")


def test_callno_volume_does_not_affect_order():
    """卷次不参与排序：同一套书的不同卷必须相等，否则对账会按卷重复计数。"""
    from booksync.core.domain.stocktake.model.callno import call_key
    assert call_key("I247.58/F425A (27)") == call_key("I247.58/F425A (51)")
    assert call_key("I247.58/F425A（27）") == call_key("I247.58/F425A")


def test_callno_slash_and_space_are_equivalent():
    """引擎输出用斜杠、馆方表里用空格，两种写法必须比出同一个键。"""
    from booksync.core.domain.stocktake.model.callno import call_key
    assert call_key("I247.58/F425A") == call_key("I247.58 F425A")


def test_callno_in_range_with_real_cell_bounds():
    """拿 25A-2-2 的真实首尾区间验证：读到的号应该在区间里，隔壁格的号不该在。

    区间是 `3.4阅览室…xlsx` 里的原文（首 `Z873B`、尾 `Z905`）。
    """
    from booksync.core.domain.stocktake.model.callno import in_range
    lo, hi = "I247.57 Z873B", "I247.57 Z905"
    for x in ("I247.57/Z873B", "I247.57/Z877", "I247.57/Z882 (2)", "I247.57/Z905"):
        assert in_range(x, lo, hi), f"{x} 应该落在 {lo}~{hi} 里"
    for x in ("I247.57/Z318", "I247.57/Z906", "I247.58/F425A"):
        assert not in_range(x, lo, hi), f"{x} 不该落在 {lo}~{hi} 里"


def test_callno_range_all_dashes_contains_nothing():
    """馆方表里第 1 层写的是 `------`（空）。那不是"包含全部"，是"这一格没登记"。"""
    from booksync.core.domain.stocktake.model.callno import in_range
    assert not in_range("I247.57/Z318", "------", "------")


def test_callno_residual_no_sorts_first():
    """只有分类号的残号（`I247.59`）排在同分类号前面，不许插进区间中间冒充一本书。"""
    from booksync.core.domain.stocktake.model.callno import call_key
    assert call_key("I247.59") < call_key("I247.59/B001")


# ── 规则 4：反推出来的格和当前格不一致时，能不能改 ─────────────
#
# 背景（2026-11-05）：I 类书架全部没贴一维码，拍摄页只能先按"面内顺序"猜格号，
# 识别读到的索书号才是真凭据。猜错了必须能改，但**不能想改就改** ——
# 改坏了两边都会留下假事实。

class FakeLocations:
    """只要能按码查格 —— ScanService.rebind_cell 只用这一个能力。"""

    def __init__(self, cells):
        self._by_code = {c.code: c for c in cells}

    def cell_by_code(self, code):
        return self._by_code.get(str(code).strip().upper())

    def count_cells(self):
        return len(self._by_code)


def _cell(cell_id, code, col=2, row=3):
    return Cell(cell_id=cell_id, code=code, stack_no=25, side_code="25A",
                col_no=col, row_no=row, floor=4)


def _rebinder(repo, cells):
    from booksync.core.domain.stocktake.service.scan_service import ScanService
    return ScanService(files=None, locations=FakeLocations(cells),
                       scans=repo, barcode=None)


def test_rebind_moves_a_done_scan_to_another_cell():
    """正常改绑：格号跟着变，读数和处置不动（它们只挂 scan，本来就该跟着走）。"""
    repo = FakeScanRepo(_scan(cell_id=3082))
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    got = svc.rebind_cell(7, "25a-2-4")
    assert got.cell_id == 3083 and got.cell_code == "25A-2-4"


def test_rebind_blocked_when_old_cell_already_has_a_conclusion():
    """原格已经有整格结论 → 拒绝。拍摄一走，那条「看完了」就落在空格上。"""
    repo = FakeScanRepo(_scan(cell_id=3082))
    repo.add_action(Action(action_id=None, scan_id=7, obs_id=None,
                           type=ActionType.CONFIRM, at="2026-11-05T00:00:00"))
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    try:
        svc.rebind_cell(7, "25A-2-4")
    except InvalidInputError as e:
        assert "整格结论" in e.message, e.message
    else:
        raise AssertionError("原格有结论还让改绑")


def test_rebind_to_taken_cell_marks_conflict_instead_of_blocking():
    """目标格已经有拍摄、两边内容对不上 → 标「异常」，不是报错卡死。

    为什么不再抛异常（2026-11-05 改）：两张拍的是**不同**的书却抢同一格，
    说明至少一张绑错了。以前一律报"这一格已经有拍摄了"，人看完只能放弃，
    数据就烂在那里。现在保留读数、标 CELL_CONFLICT、留着原格号，
    让它出现在面页「异常」里，等人回管理端指定格号。
    """
    from booksync.core.domain.stocktake.model.enums import RejectCode
    repo = FakeScanRepo(_scan(cell_id=3082),
                        [_obs(1, "I247.57", "Z301")])
    repo._scans.append(_scan(scan_id=9, cell_id=3083))
    repo._obs += [_obs(2, "I561.45", "M100", scan_id=9)]   # 完全不重合
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    got = svc.rebind_cell(7, "25A-2-4")
    assert got.status is ScanStatus.REJECTED, got.status
    assert got.reject_reasons[0].code is RejectCode.CELL_CONFLICT
    assert got.cell_id == 3082        # 位置留着，人才找得到它


def test_rebind_to_taken_cell_keeps_the_richer_scan():
    """目标格已有拍摄、两边内容重合 → 同一格的重复拍，**留读得全的那张**。

    2026-11-09 改口径（主人）：
      「第二次读出来的读数更多，就应该替代掉第一次 —— 漏读是最严重的情况，
        错读反而比较好纠正。比较原则是读数多为优先，读数一样比待处理少的。」

    以前这里一律"新的作废"。这个用例里被改绑的 scan 7 有 10 本、
    目标格上原有的 scan 9 有 9 本 → scan 7 顶上来，scan 9 进 superseded。
    """
    from booksync.core.domain.stocktake.model.enums import RejectCode
    a = [_obs(i, "I247.57", "Z3%02d" % i) for i in range(1, 11)]        # scan 7：10 本
    repo = FakeScanRepo(_scan(cell_id=3082), a)
    repo._scans.append(_scan(scan_id=9, cell_id=3083))
    b = [_obs(100 + i, "I247.57", "Z3%02d" % i, scan_id=9) for i in range(1, 10)]
    repo._obs += b                              # scan 9：9 本，9/10 重合
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    got = svc.rebind_cell(7, "25A-2-4")
    assert got.status is ScanStatus.DONE, got.status
    assert got.cell_code == "25A-2-4"
    old = repo.get(9)
    assert old.status is ScanStatus.SUPERSEDED, old.status
    assert old.reject_reasons[0].code is RejectCode.MERGED


def test_rebind_to_taken_cell_supersedes_the_poorer_scan():
    """反过来：新来的读得更少 → 新的作废，目标格原来那张留着。

    这条和上一条是一对 —— 判据是"谁读得全"，不是"谁后到"。
    """
    from booksync.core.domain.stocktake.model.enums import RejectCode
    a = [_obs(i, "I247.57", "Z3%02d" % i) for i in range(1, 10)]        # scan 7：9 本
    repo = FakeScanRepo(_scan(cell_id=3082), a)
    repo._scans.append(_scan(scan_id=9, cell_id=3083))
    b = [_obs(100 + i, "I247.57", "Z3%02d" % i, scan_id=9) for i in range(1, 11)]
    repo._obs += b                              # scan 9：10 本
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    got = svc.rebind_cell(7, "25A-2-4")
    assert got.status is ScanStatus.SUPERSEDED, got.status
    assert got.reject_reasons[0].code is RejectCode.MERGED
    assert repo.get(9).status is ScanStatus.DONE


def test_rebind_blocked_while_still_recognizing():
    """还在识别 → 拒绝。worker 正在往这条 scan 上写，改格会和它抢。"""
    repo = FakeScanRepo(_scan(status=ScanStatus.RUNNING, cell_id=3082))
    svc = _rebinder(repo, [_cell(3082, "25A-2-3"), _cell(3083, "25A-2-4")])
    try:
        svc.rebind_cell(7, "25A-2-4")
    except InvalidInputError as e:
        assert "还在识别" in e.message, e.message
    else:
        raise AssertionError("正在识别还让改格")


def test_rebind_unknown_cell_is_not_found():
    repo = FakeScanRepo(_scan(cell_id=3082))
    svc = _rebinder(repo, [_cell(3082, "25A-2-3")])
    try:
        svc.rebind_cell(7, "99Z-9-9")
    except NotFoundError:
        pass
    else:
        raise AssertionError("不存在的格也肯改")


# ── 规则 5：反推结果的置信门槛 ──────────────────────────────
#
# 认错了会把读数落到别人的格子里，比"没认出来"更糟 —— 所以宁可少认。
# 门槛（见 CellGuess.confident）：≥60% 命中 且 领先第二名 ≥3 票，且至少 3 本有号。

def test_cellguess_needs_60_percent_and_3_vote_lead():
    from booksync.core.domain.stocktake.model.cellguess import CellGuess
    ok = CellGuess(cell_code="25A-2-3", votes=23, total=24,
                   candidates=(("25A-2-3", 23), ("25A-2-4", 1)))
    assert ok.confident
    # 命中率够（20/30=67%）但只领先 1 票 → 两个格贴在一起，分不清
    tie = CellGuess(cell_code="25A-2-3", votes=20, total=30,
                    candidates=(("25A-2-3", 20), ("25A-2-4", 19)))
    assert not tie.confident
    # 只读到 2 本有号 → 样本太少，碰巧落在同一格不算结论
    tiny = CellGuess(cell_code="25A-2-3", votes=2, total=2,
                     candidates=(("25A-2-3", 2),))
    assert not tiny.confident
    # 完全没认出来
    none = CellGuess(total=24)
    assert not none.confident and none.cell_code is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✓ {fn.__name__}")
    print(f"OK · {len(fns)} 条业务规则通过")
