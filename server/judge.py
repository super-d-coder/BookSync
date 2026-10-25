# -*- coding: utf-8 -*-
"""判定（verdict）。口径 = 任务书 §二·4「格内单调性」，不是「区间归属」。

为什么不能用区间判错架：馆方《每列索书号》是**实际摆放值**（馆长确认），
表里已含错架 —— 用被污染的边界判定会产生**假绿**（真错架判正常）。

第一版口径（冻结）：
    读不全 / MONO_AMBIG / CUTTER_LEAD_GUESSED          → suspect
    格内从左到右不递增（sort_key 比，复本相等允许）      → suspect（逆序对两端都标）
    跨格首尾不衔接（有相邻格观测时才查）                → suspect
    不在**条码指定的这一格**的区间内                   → suspect（并给出疑似应归哪格）
    整格都不属于本格区间                                → 整格 suspect（可能拍错格/整格搬迁）
    被 cell_ranges_anomaly 标记的可疑格                → 区间不可信，该判据跳过；格内全部 suspect
    其余                                              → ok

红线：**全部命中项一律 suspect，绝不判 misplaced** —— 误报红灯让馆员白跑，
比读不出更糟。红灯数量不是 KPI。

★ 2026-10-25 修「区间归属」：原实现拿全面 48 格去比，一本书命中两格就报
「落在多个格区间」。但格位是**解条码得到的**、唯一确定，比别的格没有意义 ——
这条表述来自 10-19「只有面级范围」的版本，10-21 拿到格级表后本应改成
「只比本格」。现改为：只比本格区间；不在 → 黄，且若恰好落在另一个格就回填
target_cell「疑似应归 X」。这同时让 target_side/target_cell 第一次有值。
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
    """本面各格的观测区间，**已排除台账里的可疑格**。

    2026-10-25 修：34B-4-3 的终点在原表里填成 J652.1/L712（横跨 6 格），
    这条越界区间会让 5-2 的正常书同时命中 4-3 与 5-2，凭空判黄。
    坏区间不该参与判定 —— 见 seed.find_anomalies 的说明。
    """
    rows = conn.execute(
        "SELECT cell_id, from_no, to_no FROM cell_ranges"
        " WHERE side=? AND scope='cell' AND from_no IS NOT NULL AND to_no IS NOT NULL"
        " AND cell_id NOT IN (SELECT cell_id FROM cell_ranges_anomaly)",
        (side,)).fetchall()
    return [(r["cell_id"], sort_key(r["from_no"]), sort_key(r["to_no"])) for r in rows]


def _range_of_cell(conn, cell_id):
    """条码指定的这一格的观测区间；台账里的可疑格 / 无区间 → None（跳过该判据）。"""
    bad = conn.execute("SELECT 1 FROM cell_ranges_anomaly WHERE cell_id=?",
                       (cell_id,)).fetchone()
    if bad:
        return None
    r = conn.execute(
        "SELECT from_no, to_no FROM cell_ranges WHERE cell_id=? AND scope='cell'"
        " AND from_no IS NOT NULL AND to_no IS NOT NULL ORDER BY seg LIMIT 1",
        (cell_id,)).fetchone()
    return (r["from_no"], r["to_no"]) if r else None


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


def _why(r):
    """把机器标记翻译成人话，并写出**具体候选值** —— 不再出现 MONO_AMBIG 这类黑话。"""
    if not r.get("call_no"):
        return "索书号没读出来"
    out = []
    if not r.get("complete"):
        cls = r.get("cls") or ""
        out.append(f"只读到分类号 {cls}，缺种次号（书标「/」后面那一截）"
                   if cls else "索书号没读全")
    flags = set(r.get("flags") or [])
    if "MONO_AMBIG" in flags:
        cur = r.get("cls")
        alts = [a for a in (r.get("cls_alts") or []) if a][:3]
        out.append("分类号有两种读法，系统判不出该用哪个：" + " / ".join([cur or "?"] + alts)
                   if alts else "分类号有两种读法，系统判不出该用哪个")
    if "CUTTER_LEAD_GUESSED" in flags:
        cur = r.get("cutter") or "?"
        alts = [a for a in (r.get("cutter_alts") or []) if a][:3]
        if alts and all(len(a) <= 1 for a in alts):
            out.append(f"种次号首字母是系统猜的（当前读作 {cur}），也可能是 " + " / ".join(alts))
        elif alts:
            out.append("种次号首字母是系统猜的，可能是 " + " 或 ".join([cur] + alts))
        else:
            out.append("种次号首字母是系统猜的")
    return "；".join(out)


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
        why = {"overrun": "本格在馆方区间表里终点越界（疑为填错），区间不能用来判断",
               "inverted": "本格在馆方区间表里起点大于终点（填错了）",
               "empty": "本格在馆方表里是空位"}.get(
                   anomaly["kind"], f"本格区间被标为可疑（{anomaly['kind']}）")
        for i in range(n):
            mark(i, why)

    # 1) 读不全 / 歧义 —— 说人话，并把具体候选值写出来
    for i, r in enumerate(records):
        why = _why(r)
        if why:
            mark(i, why)

    # 2) 格内单调性（核心）：逆序对两端都标 —— 分不清谁错，宁可多黄
    order = sorted(range(n), key=lambda i: records[i].get("x") or 0)
    keyed = [(i, sort_key(records[i]["call_no"]))
             for i in order if records[i].get("call_no")]
    for a in range(1, len(keyed)):
        i_prev, k_prev = keyed[a - 1]
        i_here, k_here = keyed[a]
        if k_here < k_prev:
            mark(i_prev, f"顺序反了：它应排在右邻「{records[i_here]['call_no']}」之后")
            mark(i_here, f"顺序反了：它应排在左邻「{records[i_prev]['call_no']}」之前")

    # 3) 跨格首尾衔接（蛇形链上前一格有观测时才查）
    if cell_id and keyed:
        prev_last = _neighbor_last_call_no(conn, cell_id)
        if prev_last:
            i_first, k_first = keyed[0]
            if k_first < sort_key(prev_last):
                mark(i_first, f"接不上左边那一格：上一格最后是 {prev_last}，这本比它还小")

    # 4) 本格区间归属（只比条码指定的这一格）
    #    区间只用来「提示可能不对」，不用来证明正确 —— 馆方表是实际摆放值，
    #    已被错架污染，靠它判绿会产生假绿（任务书 §二·4）。
    my_range = _range_of_cell(conn, cell_id) if cell_id else None
    outside = 0
    judged = 0
    if my_range:
        kf, kt = sort_key(my_range[0]), sort_key(my_range[1])
        others = ([(cid, a, b) for cid, a, b in _ranges_of_side(conn, side)
                   if cid != cell_id] if side else [])
        for i, r in enumerate(records):
            if not (r.get("call_no") and r.get("complete")):
                continue
            judged += 1
            k = sort_key(r["call_no"])
            if kf <= k <= kt:
                continue
            outside += 1
            hit = [cid for cid, a, b in others if a <= k <= b]
            rng = f"本格范围 {my_range[0]} ~ {my_range[1]}"
            if len(hit) == 1:
                mark(i, f"这个索书号不属于本格（{rng}），像是 {hit[0]} 的书")
                verdicts[i]["target_side"] = side
                verdicts[i]["target_cell"] = hit[0]
            else:
                mark(i, f"这个索书号不属于本格（{rng}）")

    # 5) 整格都不在本格区间 → 不判红，整格 suspect（可能拍错格/整格搬迁）
    if judged >= 3 and outside == judged:
        tgt = sorted({v["target_cell"] for v in verdicts if v["target_cell"]})
        msg = (f"整格都像 {tgt[0]} 的书（{outside} 本全部不在本格范围内）：可能拍错格了"
               if len(tgt) == 1
               else "整格都不在本格范围：可能拍错格，或这一整格被搬过")
        for i in range(n):
            mark(i, msg)

    return verdicts


def summarize(verdicts):
    s = {"total": len(verdicts), "ok": 0, "misplaced": 0, "suspect": 0}
    for v in verdicts:
        s[v["verdict"]] += 1
    return s
