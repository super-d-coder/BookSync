# -*- coding: utf-8 -*-
"""面级对账：馆方应有 vs 实际读到。

为什么单位是「面」不是「格」
--------------------------
馆方系统的架位号只到面（`21架A面`），格是我们自己贴的条码。
所以"这一格应该有什么"这个数据在馆方那边**不存在**，只有"这一面应该有哪些书"。

为什么键是「种」不是「册」
------------------------
我们读不出册次（书标上的 `(1)(2)` 太小）。库里 `I227.1/B329 (1)` 和 `(4)`
如果当成两条，会把"同一种的第二个复本"报成缺失 —— 全是误报。
所以归一化时**去掉册次，按种比**。

代价（已知并接受，必须告诉馆方）：
    同一种有 5 册、丢了 3 册 → 种数不变 → 发现不了。
所以同时给两个数：种数差（准，不会误报）和条数差（敏感，但混着漏读）。
"""
import re
from typing import Dict, Optional, Tuple

from ..adapter.port import ICatalogPort, ILocationRepository, IScanRepository
from ..model.valobj import (ExtraBook, MissingBook, SideInfo, SideReconcile)
from ....types.exception import NotFoundError

_BRACKET = re.compile(r"\s*[（(]\s*\d+\s*[)）]\s*[0-9A-Z]*\s*$")
r"""去册次。**必须和 `catalog_xlsx.normalize_call_no` 一字不差**，否则差集全是误报。

四种形态都要剥（2026-11-16，按全量 6045 条含册次的号逐一验过）：
`(4)` 标准 / `(2)2` 括号后跟数字（983 条）/ `(6）` 全角括号（3 条）/
`(3)1C` 括号后跟数字+字母（24 条）。
旧正则只认「半角括号 + 结尾、括号后只有数字」，后三种全漏 ——
清单键会留下 `I217.1/L701 (2)2`，而识别侧 base 是 `I217.1/L701`，
对账会同时报「缺一本」和「多一本」。"""


def _within_one(a: str, b: str) -> bool:
    """编辑距离是否 ≤1（替换/增/删各算 1）。长度差超过 1 直接否。"""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    if la > lb:
        a, b = b, a
    i = j = diff = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1; j += 1
        else:
            diff += 1
            if diff > 1:
                return False
            j += 1
    return True


def normalize_call_no(call_no: Optional[str]) -> Optional[str]:
    """完整索书号 -> 统一写法；去册次。

    人工改号存的是整串（`J652.1/D582`），不是分类号和种次号两段，
    所以这里单独有一个入口。去册次的口径必须和 `normalize()` 一致，
    否则差集里会混进一堆"只差 (2)"的假记录。
    """
    if not call_no:
        return None
    return _BRACKET.sub("", str(call_no).strip().upper()).strip() or None


def normalize(cls: Optional[str], cutter: Optional[str]) -> Optional[str]:
    """(分类号, 种次号) -> 统一写法的索书号；去册次。

    和 `infrastructure/reference/catalog_xlsx.normalize_call_no` 同一个口径 ——
    两边必须一致，否则差集全是误报。这份是 domain 侧的，不依赖 Excel 读取。
    """
    if not cls:
        return None
    c = str(cls).strip().upper()
    u = str(cutter).strip().upper() if cutter else ""
    return normalize_call_no(f"{c}/{u}" if u else c)


class ReconcileService:
    def __init__(self, scans: IScanRepository,
                 locations: ILocationRepository,
                 catalog: ICatalogPort):
        self.scans = scans
        self.locations = locations
        self.catalog = catalog

    # ── 单个面 ──

    def side(self, round_id: int, side_code: str,
             done_count: Optional[int] = None,
             reviewed_count: Optional[int] = None) -> SideReconcile:
        info = self._find(side_code)
        rows = self.scans.readings_of_side(round_id, info.stack_no, info.side)

        read_map: Dict[str, str] = {}          # 索书号 -> 第一次读到的格位码
        read_volumes = 0
        pending = 0                            # 人标了"读不出"，号不可知
        for r in rows:
            if r.action == "unreadable":
                pending += 1
                continue
            # 人工改过号就以人工为准 —— 否则复核等于没做（见 readings_of_side 的注释）
            cn = normalize_call_no(r.corrected) or normalize(r.cls, r.cutter)
            if not cn:
                continue
            read_volumes += 1
            read_map.setdefault(cn, r.cell_code)

        cat = self.catalog.side(info.side_code)
        done = (done_count if done_count is not None
                else self.scans.done_cells_by_side(round_id).get(info.side_code, 0))
        reviewed = (reviewed_count if reviewed_count is not None
                    else self.scans.reviewed_cells_by_side(round_id).get(info.side_code, 0))

        if cat is None:
            # 没有馆方数据：只能报"读到了多少"，不能判对错。
            return SideReconcile(side_code=info.side_code, has_catalog=False,
                                 floor=info.floor,
                                 read_titles=len(read_map), read_volumes=read_volumes,
                                 pending=pending,
                                 cells_total=info.cells_total, cells_done=done,
                                 cells_reviewed=reviewed)

        missing = tuple(
            MissingBook(call_no=cn, title=cat.title_of.get(cn))
            for cn in sorted(cat.call_nos) if cn not in read_map)
        extra = tuple(
            ExtraBook(call_no=cn, cell_code=cell)
            for cn, cell in sorted(read_map.items()) if cn not in cat.call_nos)

        return SideReconcile(
            side_code=info.side_code, has_catalog=True, floor=info.floor,
            catalog_titles=cat.titles, catalog_volumes=cat.volumes,
            read_titles=len(read_map), read_volumes=read_volumes,
            pending=pending,
            cells_total=info.cells_total, cells_done=done, cells_reviewed=reviewed,
            missing=missing, extra=extra)

    # ── 全部面（管理端主视图）──

    def all_sides(self, round_id: int) -> Tuple[SideReconcile, ...]:
        """全部 130 个面。**没拍过的面不查读数** —— 否则 130 次联表查询要 1.2 秒，
        而其中 129 个面的答案恒等于"读到 0 条"。"""
        done = self.scans.done_cells_by_side(round_id)
        reviewed = self.scans.reviewed_cells_by_side(round_id)
        out = []
        for info in self.locations.list_sides():
            n = done.get(info.side_code, 0)
            rv = reviewed.get(info.side_code, 0)
            if n == 0:
                cat = self.catalog.side(info.side_code)
                out.append(SideReconcile(
                    side_code=info.side_code, has_catalog=cat is not None,
                    floor=info.floor,
                    catalog_titles=cat.titles if cat else 0,
                    catalog_volumes=cat.volumes if cat else 0,
                    cells_total=info.cells_total, cells_done=0,
                    cells_reviewed=0))
                continue
            out.append(self.side(round_id, info.side_code, n, rv))
        return tuple(out)

    # ── 形近候选：改号时给用户点，不用打字 ──

    def has_catalog(self, side_code: Optional[str]) -> bool:
        """这一面有没有馆方清单。

        界面必须能分开这两件事，否则会当着人的面撒谎：**没清单**和
        **清单里没有相差一个字符的号**都返回空候选，但一句是事实，一句是错的
        （实测 25A 有 499 种清单，改号时对 `K825.6` 返回空，旧界面写的是
        "这一面还没有馆方清单"）。
        """
        if not side_code:
            return False
        try:
            info = self._find(side_code)
        except NotFoundError:
            return False
        return self.catalog.side(info.side_code) is not None

    def suggest(self, call_no: str, side_code: Optional[str] = None,
                limit: int = 12) -> Tuple[Dict[str, Optional[str]], ...]:
        """给出「库里真实存在」的形近索书号，带书名（人靠书名挑，不只靠号）。

        两种比法，看 target 是什么：
          · 全串（有 /）：与库里的完整号比编辑距离 ≤1 —— 修 OCR 单字符误读
          · 残号（无 /，只有分类号，实测 25A 整批 I247.57）：与库里号的
            **分类号部分**比 —— 拿 7 个字符去比 12 个字符的全串永远比不中
            （2026-10-29 实测返回 0 条，此功能此前从未被真数据打过）
        返回 [{call_no, title}]，按（长度, 号）稳定排序。
        """
        target = (call_no or "").strip().upper()
        if not target:
            return ()
        pool = None
        if side_code:
            cat = self.catalog.side(side_code)
            pool = cat.call_nos if cat else None
        if pool is None:
            # 这一面没有馆方数据（比如 J 类还没导）→ 无法给候选。
            # 不要退到全库去找：拿 J 类的号去 I 类库里搜，永远搜不到，
            # 却会让界面显示"没有候选"，掩盖真正的原因是"没有库"。
            return ()
        has_cutter = "/" in target
        titles = self.catalog.side(side_code).title_of if side_code else {}
        hits = []
        seen_cls = set()          # 残号场景：同一分类号只出一条代表，
                                  # 让 12 个名额覆盖尽量多的分类号段
        for cn in sorted(pool):
            if has_cutter:
                ok = _within_one(target, cn)
            else:
                ok = _within_one(target, cn.split("/")[0])
                if ok:
                    cls = cn.split("/")[0]
                    if cls in seen_cls:
                        continue
                    seen_cls.add(cls)
            if ok:
                hits.append(cn)
        # 短的优先（更像同一个号），再按字典序稳定排序
        hits.sort(key=lambda x: (len(x), x))
        return tuple({"call_no": cn, "title": titles.get(cn)} for cn in hits[:limit])

    # ── 内部 ──

    def _find(self, side_code: str) -> SideInfo:
        code = side_code.strip().upper()
        # 优先精确查（一行 SQL、只暴露这一面）；实现方没给这个方法时退回遍历。
        by_code = getattr(self.locations, "side_by_code", None)
        if callable(by_code):
            info = by_code(code)
            if info is not None:
                return info
        for info in self.locations.list_sides():
            if info.side_code == code:
                return info
        raise NotFoundError(f"没有 {side_code} 这个面（应形如 21A）")
