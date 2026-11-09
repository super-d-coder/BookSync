# -*- coding: utf-8 -*-
"""用**当前**解析器重算历史 OCR 读数（只补空、只去掉猜出来的假号）。

背景（2026-11-08）：`parse.py` 修了三件事 —— 两位尾字母（`H895AB`）、
册次不再漏成裸 `1`、类号形状放宽。但库里存的是旧版结果，于是界面上会出现
「原文明明读到 H895AA，种次号却是空 / H1」——不是显示层 bug，是**存量没重算**。

用法（项目根）：

    python tools/reparse.py              # 只看报告，不写库
    python tools/reparse.py --apply      # 写库（会先自动备份 db）

两条硬规矩：

1. **人工已定性的读数一律不动**：有未撤销的 `correct` / `empty` 处置就跳过。
   `source='manual'` 的补录也不动。
2. **只做「更可信」的方向**：旧号空 → 补上；旧号是猜的（`alternatives` 非空）
   → 换成不猜的真号。旧号可靠却和新结果冲突的，只列出来，不自动改。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.spine import parse as P  # noqa: E402

DB = ROOT / "data" / "runtime" / "booksync.db"


def load_rows(con: sqlite3.Connection):
    cur = con.cursor()
    # 被人工定性的 obs：未撤销的 correct / empty
    revoked = {r[0] for r in cur.execute(
        "select revokes from actions where revokes is not null and revokes != ''")}
    settled = set()
    for aid, oid, typ in cur.execute(
            "select action_id, obs_id, type from actions "
            "where obs_id is not null and type in ('correct', 'empty')"):
        if aid not in revoked:
            settled.add(oid)
    rows = cur.execute(
        "select obs_id, scan_id, source, cls_raw, cutter_raw, "
        "coalesce(volume_raw,''), coalesce(alternatives,''), fragments "
        "from observations where fragments is not null").fetchall()
    return rows, settled


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只出报告）")
    args = ap.parse_args()

    if not DB.exists():
        print("找不到库：", DB)
        return 2

    con = sqlite3.connect(str(DB))
    rows, settled = load_rows(con)

    by_scan: dict[int, list] = defaultdict(list)
    for r in rows:
        try:
            frag = json.loads(r[7])
        except Exception:                                   # noqa: BLE001
            continue
        toks = [P.Tok(text=str(t), score=float(s), h=10.0) for _, t, s in frag]
        by_scan[r[1]].append((r, toks))

    fill, deguess, conflict, skipped = [], [], [], 0
    stitch_fix, clear_fake = [], []
    for sid, items in by_scan.items():
        # 第一轮：不给上下文
        first = []
        for r, toks in items:
            mc = (r[3] or "")[:1] or "I"
            first.append((r, mc, P.parse(toks, mc)))
        heads = Counter(p.cutter[0] for _, _, p in first
                        if p.cutter and p.cutter[:1].isalpha())
        hint = heads.most_common(1)[0][0] if heads else None

        for (r, mc, p), (_, toks) in zip(first, items):
            oid, _, source, old_cls, old_cut, old_vol, old_alt, _ = r
            if source != "ocr" or oid in settled:
                skipped += 1
                continue
            if not p.cutter and hint:
                p2 = P.parse(toks, mc, head_hint=hint)
                if p2.cutter:
                    p = p2

            new = (p.cls, p.cutter, p.volume or "")
            old = (old_cls, old_cut, old_vol or "")
            if new == old:
                continue

            # ★ 只重算**这次修复真正覆盖的两类**，别的一律不动。
            # 整批重放会把新解析器的误伤也写进去（实测 `R573→H3294`、
            # `B1→空`、`I247.57→I247` 都是坏方向）。
            two_tail = bool(p.cutter and re.match(r"^[A-Z]\d{1,4}[A-Z]{2}", p.cutter))
            old_fake = bool(re.match(r"^[A-Z]\d$", old_cut or ""))   # H1/H2/S1/S2…
            # ③ 拼接纠正：旧 `Z7453`（字母+4位数字，多一位）→ 新 `Z453`
            stitch = bool(old_cut and re.fullmatch(r"[A-Z]\d{4}", old_cut)
                          and p.cutter and len(p.cutter) == 4
                          and p.cutter[0] == old_cut[0])
            # ④ 清假号：旧 `B1`/`Z1`（2 字符，原文里根本没有这个号）→ 现在读不出
            clear = bool(old_cut and len(old_cut) <= 2 and not p.cutter)

            if two_tail:
                fill.append((oid, sid, old, new, p.cutter_guessed_from))
            elif stitch:
                stitch_fix.append((oid, sid, old, new))
            elif clear:
                clear_fake.append((oid, sid, old, new))
            elif old_fake and p.cutter and len(p.cutter) >= 5:
                deguess.append((oid, sid, old, new))
            else:
                conflict.append((oid, sid, old, new))

    print("库：%s" % DB)
    print("可重算读数 %d 条（人工已定性跳过 %d 条）" % (len(rows), skipped))
    print()
    print("① 补空（旧种次号为空 → 现在读得出）      %d 条" % len(fill))
    print("② 去猜（旧号是蒙的 → 现在是真读到的）    %d 条" % len(deguess))
    print("③ 冲突（旧号可靠但和新结果不同，不动）  %d 条" % len(conflict))
    print("④ 拼接纠正（Z7453 → Z453，多一位）      %d 条" % len(stitch_fix))
    print("⑤ 清假号（B1/Z1 这种 2 字符，原文里没有）%d 条" % len(clear_fake))
    print()
    for title, lst in (("④ 拼接纠正", stitch_fix), ("⑤ 清假号", clear_fake)):
        for oid, sid, old, new in lst:
            print("  %s obs %s scan %s  %s/%s -> %s/%s"
                  % (title, oid, sid, old[0] or "", old[1] or "", new[0] or "", new[1] or ""))
    if stitch_fix or clear_fake:
        print()
    for title, lst in (("① 补空", fill), ("② 去猜", deguess), ("③ 冲突", conflict)):
        if not lst:
            continue
        print("=== %s（前 12 条）===" % title)
        for oid, sid, old, new, *rest in lst[:12]:
            print("  obs %-5s scan %-3s %s -> %s/%s %s"
                  % (oid, sid, old[0] or "", new[0] or "", new[1] or "", new[2]))
        print()

    if not args.apply:
        print("（只是报告，没写库。确认无误后加 --apply）")
        return 0
    if not (fill or deguess or stitch_fix or clear_fake):
        print("没有需要写的。")
        return 0

    bak = DB.with_name("booksync.db.bak-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(DB, bak)
    print("已备份：", bak)

    cur = con.cursor()
    for oid, _, _, new, _ in fill + [(o[0], o[1], o[2], o[3], None) for o in deguess]:
        cls, cut, vol = new
        cur.execute(
            "update observations set cls_raw=?, cutter_raw=?, volume_raw=?, alternatives='[]' "
            "where obs_id=? and source='ocr'", (cls, cut, vol or None, oid))
    for oid, _, _, new in stitch_fix:
        cls, cut, vol = new
        cur.execute(
            "update observations set cls_raw=?, cutter_raw=?, volume_raw=?, alternatives='[]' "
            "where obs_id=? and source='ocr'", (cls, cut, vol or None, oid))
    for oid, _, _, _ in clear_fake:
        cur.execute("update observations set cutter_raw=NULL, alternatives='[]' "
                    "where obs_id=? and source='ocr'", (oid,))
    con.commit()
    print("已写入 %d 条（补空 %d + 去猜 %d）。" % (len(fill) + len(deguess), len(fill), len(deguess)))
    print("注意：界面/接口有缓存的话，刷新一下才看得到。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
