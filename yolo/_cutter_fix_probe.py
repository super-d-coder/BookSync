# -*- coding: utf-8 -*-
"""离线验证：把种次号正则放宽一位尾字母，25A3-2 能救回多少本。

不重跑 OCR —— 直接吃 data/runtime/cache 里的扫描结果，
只重跑 build_records（毫秒级），所以能快速对比"改前/改后"。
"""
import json
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.engine import rules, build  # noqa: E402

CACHE = ROOT / "data" / "runtime" / "cache"


def load_hits(stem, band, variants=("orig", "clahe")):
    """合并两路扫描（引擎里是 merge_variants_all，这里按 x 去重近似）。"""
    from booksync.core.infrastructure.recognizer.engine import scan
    from booksync.core.infrastructure.recognizer.engine.run_all import hits_from_json
    per = []
    for v in variants:
        f = CACHE / f"{stem}_{band}_seg2_medium_{v}_scan.json"
        if f.exists():
            per.append(hits_from_json(json.loads(f.read_text(encoding="utf-8"))))
    if not per:
        return []
    if len(per) == 1:
        return per[0]
    merged, _ = scan.merge_variants_all(per)
    return merged


def summarize(tag, built):
    recs = built["records"]
    n = len(recs)
    comp = sum(1 for r in recs if r["complete"])
    print(f"\n[{tag}] records={n}  complete={comp} ({comp/n:.0%})"
          if n else f"\n[{tag}] records=0")
    for r in recs:
        flag = "" if r["complete"] else "   <<< 缺种次号"
        print(f"   #{r['index']:<2} x={r['x']:>7.1f}  {r['call_no']:<20}{flag}")
    return n, comp


for stem, bands in (("25A3-2", {"label": (867, 1063), "spine": (88, 867)}),
                    ("25A1-3", {"label": (753, 923), "spine": (77, 753)})):
    lab = load_hits(stem, f"label_{bands['label'][0]}-{bands['label'][1]}")
    spn = load_hits(stem, f"spine_{bands['spine'][0]}-{bands['spine'][1]}")
    print("=" * 76)
    print(f"# {stem}   书标带 {len(lab)} 块 / 书脊带 {len(spn)} 块")

    orig_re = rules.CUTTER_RE
    b0 = build.build_records(lab, spn, "I")
    summarize("现状 CUTTER_RE 原样", b0)

    # 放宽：允许 4 位数字后跟一位尾字母（F425A / F425C 这类「同著者不同作品」）
    rules.CUTTER_RE = re.compile(r"^[A-Z]\d{1,4}[A-Z]?(?:-\d{1,3})?$")
    b1 = build.build_records(lab, spn, "I")
    summarize("放宽 CUTTER_RE（允尾字母）", b1)
    rules.CUTTER_RE = orig_re          # ← 必须还原，否则下一张图的"现状"是假的
