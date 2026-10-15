# -*- coding: utf-8 -*-
"""双指标评估：**索书号 与 书名 同等重要**。

为什么要并列：馆方表里两者都有（题名 + 索书号 + 架位号），
所以它们是两条可以**互相反查**的独立通道 ——
索书号读不准时可以用书名去反查，书名读不准时可以用索书号去反查。
只报索书号一个指标，等于主动放弃了一半信息。

【书名的评估口径】书名是从整条书脊上截出来的文本，天然混杂着
系列名 / 作者 / 出版社，所以不能要求「完全相等」。这里用两级口径：
  · 严格：去标点后，真值书名完整出现在该条记录的文本里
  · 宽松：最长公共子串 >= 4 个字（中文 4 字已很有辨识度）
分母用真值本数（覆盖率口径）：**有多少本真值书的书名被至少一条记录命中**。

用法：
    python reader2/score.py 1 1处理
"""
import json
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from reader2 import config as C  # noqa: E402
from reader2 import rules  # noqa: E402

PUNCT = re.compile(r"[\s·、，,。．.・:：;；!！?？\-—–（）()\[\]【】《》<>\u3000]")


def clean(s):
    return PUNCT.sub("", s or "")


def lcs_len(a, b):
    if not a or not b:
        return 0
    return SequenceMatcher(None, a, b).find_longest_match(0, len(a), 0, len(b)).size


def score_call_no(records, books):
    gold = [rules.norm_callno(b["call_no"]) for b in books]
    pred = [rules.norm_callno(r["call_no"]) for r in records if r.get("call_no")]
    hit = sum((Counter(gold) & Counter(pred)).values())
    return hit, len(gold), sorted((Counter(gold) - Counter(pred)).elements())


def score_title(records, books, min_lcs=4):
    """书名覆盖率：有多少本真值书的书名被某条记录命中。"""
    texts = [clean(r.get("title_text", "")) for r in records]
    strict, loose, missed = 0, 0, []
    for b in books:
        t = clean(b.get("title", ""))
        if not t:
            continue
        if any(t and t in x for x in texts):
            strict += 1
            loose += 1
        elif any(lcs_len(t, x) >= min_lcs for x in texts):
            loose += 1
        else:
            missed.append(b.get("title", ""))
    return strict, loose, len(books), missed


def main():
    stems = sys.argv[1:] or ["1", "1处理"]
    truth = json.loads(C.TRUTH_FILE.read_text(encoding="utf-8"))["books"]
    print(f"真值：{len(truth)} 本   （索书号与书名并列评估）\n")
    print(f"{'图':<10}{'读出':>5}{'索书号正确':>12}{'书名严格':>10}{'书名宽松':>10}")
    print("-" * 52)
    for stem in stems:
        f = C.OUT_DIR / f"{stem}_result.json"
        if not f.exists():
            print(f"{stem:<10} 无结果文件")
            continue
        recs = json.loads(f.read_text(encoding="utf-8"))["records"]
        ch, ct, _ = score_call_no(recs, truth)
        sh, sl, _, _ = score_title(recs, truth)
        print(f"{stem:<10}{len(recs):>5}{ch:>8} ({ch/ct:.0%}){sh:>6} ({sh/ct:.0%}){sl:>6} ({sl/ct:.0%})")


if __name__ == "__main__":
    main()
