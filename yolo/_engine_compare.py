# -*- coding: utf-8 -*-
"""对照实验：当前引擎（整带直读）在这两张图上读出多少本。

只为回答一个问题：这两张图上，**引擎失败在识别还是失败在分割**。
"""
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.engine import run_all  # noqa: E402

for name in ("25A3-2.jpg", "25A1-3.jpg"):
    p = ROOT / "data" / "book" / name
    print("\n" + "=" * 70)
    print(f"# {name}")
    print("=" * 70)
    r = run_all.run(p, fresh=True, use_truth=False, main_class="I")
    recs = r["records"]
    print(f"\n>>> {name}: records={len(recs)}  "
          f"complete={sum(1 for x in recs if x['complete'])}  "
          f"bands={r['bands']}")
    for x in recs:
        print(f"   #{x['index']:<2} x={x['x']:>7.1f}  {x['call_no']:<22}"
              f" complete={x['complete']}  {' '.join(x['flags'])}")
