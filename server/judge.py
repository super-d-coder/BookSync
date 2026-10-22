# -*- coding: utf-8 -*-
"""判定（verdict）。口径 = 任务书 §二·4「格内单调性」，不是「区间归属」。

为什么不能用区间判错架：馆方《每列索书号》是**实际摆放值**（馆长确认），
表里已含错架 —— 用被污染的边界判定会产生**假绿**（真错架判正常）。

第一版口径（冻结）：
    读不全 / MONO_AMBIG / CUTTER_LEAD_GUESSED          → suspect
    格内从左到右不递增（sort_key 比，复本相等允许）      → suspect（逆序对两端都标）
    跨格首尾不衔接（有相邻格观测时才查）                → suspect
    落在多个格区间 / 一个都不落（cell_ranges 仅参考基线）→ suspect
    整格都不属于本面                                   → 整格 suspect（可能拍错格/整格搬迁）
    被 cell_ranges_anomaly 标记的可疑格                → 格内全部 suspect
    其余                                              → ok

红线：**全部命中项一律 suspect，绝不判 misplaced** —— 误报红灯让馆员白跑，
比读不出更糟。红灯数量不是 KPI。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reader2.rules import sort_key  # noqa: E402

SUSPECT_FLAGS = {"MONO_AMBIG", "CUTTER_LEAD_GUESSED", "CLS_ONLY",
                 "CLS_MISSING", "CUTTER_MISSING"}


def _ranges_of_side(conn, side):
    rows = conn.execute(
        "SELECT cell_id, from_no, to_no FROM cell_ranges"
        " WHERE side=? AND scope='cell' AND from_no IS NOT NULL AND to_no IS NOT NULL",
        (side,)).fetchall()
    return [(r["cell_id"], sort_key(r["from_no"]), sort_key(r["to_no"])) for r in rows]


def _neighbor_last_call_no(conn, cell_id):
    """蛇形链上前一格的「当前结果」里最右一本（有观测才有）。"""
    try:
        side, row, layer = cell_id.split("-")
        row, layer = int(row), int(layer)
    except ValueError:
        return None
    prev = f"{side}-{row}-{layer - 1}" if layer > 1 else (
        f"{side}-{row - 1}-6" if row > 1 else None)
    if not prev:
        return None
    cap = conn.execute(
        "SELECT capture_id FROM captures WHERE cell_id=? AND status IN ('ok','partial')"
        " ORDER BY rowid DESC LIMIT 1", (prev,)).fetchone()
    if not cap:
        return None
    it = conn.execute(
        "SELECT call_no FROM items WHERE capture_id=? AND call_no IS NOT NULL"
        " ORDER BY x DESC LIMIT 1", (cap["capture_id"],)).fetchone()
    return it["call_no"] if it else None


def judge(conn, cell_id, records):
    """-> [{verdict, reason, target_side, target_cell} ...] 与 records 一一对应。"""
    n = len(records)
    verdicts = [{"verdict": "ok", "reason": None,
                 "target_side": None, "target_cell": None} for _ in range(n)]
    side = cell_id.split("-")[0] if cell_id and "-" in cell_id else None

    def mark(i, reason):
        if verdicts[i]["verdict"] == "ok":
            verdicts[i]["verdict"] = "suspect"
            verdicts[i]["reason"] = reason
        elif reason not in (verdicts[i]["reason"] or ""):
            verdicts[i]["reason"] += "；" + reason

    # 0) 可疑格台账：整格 suspect
    anomaly = None
    if cell_id:
        anomaly = conn.execute(
            "SELECT kind, detail FROM cell_ranges_anomaly WHERE cell_id=?",
            (cell_id,)).fetchone()
    if anomaly:
        for i in range(n):
            mark(i, f"本格在馆方区间台账中标记为可疑（{anomaly['kind']}）")

    # 1) 读不全 / 歧义标记
    for i, r in enumerate(records):
        if not r.get("complete"):
            mark(i, "索书号不完整")
        hit = SUSPECT_FLAGS & set(r.get("flags") or [])
        if hit - {"CLS_ONLY", "CLS_MISSING", "CUTTER_MISSING"}:
            mark(i, "识别有歧义（" + ",".join(sorted(hit)) + "）")

    # 2) 格内单调性（核心）：逆序对两端都标 —— 分不清谁错，宁可多黄
    order = sorted(range(n), key=lambda i: records[i].get("x") or 0)
    keyed = [(i, sort_key(records[i]["call_no"]))
             for i in order if records[i].get("call_no")]
    for a in range(1, len(keyed)):
        i_prev, k_prev = keyed[a - 1]
        i_here, k_here = keyed[a]
        if k_here < k_prev:
            mark(i_prev, f"格内顺序异常（与右侧 {records[i_here]['call_no']} 逆序）")
            mark(i_here, f"格内顺序异常（与左侧 {records[i_prev]['call_no']} 逆序）")

    # 3) 跨格首尾衔接（蛇形链上前一格有观测时才查）
    if cell_id and keyed:
        prev_last = _neighbor_last_call_no(conn, cell_id)
        if prev_last:
            i_first, k_first = keyed[0]
            if k_first < sort_key(prev_last):
                mark(i_first, f"与相邻格断层（前一格末尾 {prev_last}）")

    # 4) 区间归属（cell_ranges 只是参考基线，仅升黄）
    ranges = _ranges_of_side(conn, side) if side else []
    outside_side = 0
    judged = 0
    for i, r in enumerate(records):
        if not (r.get("call_no") and r.get("complete")):
            continue
        judged += 1
        k = sort_key(r["call_no"])
        hits = [cid for cid, kf, kt in ranges if kf <= k <= kt]
        if not hits:
            mark(i, "不落在本面任何格区间（参考基线）")
            outside_side += 1
        elif len(hits) > 1:
            mark(i, "落在多个格区间（参考基线，区间互有重叠）")

    # 5) 整格都不属于本面 → 不判红，整格 suspect（可能拍错格/整格搬迁）
    if judged >= 3 and outside_side == judged:
        for i in range(n):
            mark(i, "整格都不在本面范围：可能拍错格/整格搬迁")

    return verdicts


def summarize(verdicts):
    s = {"total": len(verdicts), "ok": 0, "misplaced": 0, "suspect": 0}
    for v in verdicts:
        s[v["verdict"]] += 1
    return s
