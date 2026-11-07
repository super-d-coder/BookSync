# -*- coding: utf-8 -*-
"""「猜一个上去」规则的回归检查（2026-11-07 加）。

背景：`23B-10-2` 有五本书种次号被读成 `JOOOL`/`JOOOB`/`JOOOH`（真值 `J000L`/`J000B`/`J000H`），
只差 `O`↔`0`，但格式规则不认 → 界面上这些书"读不出种次号"。
主人拍板：**猜不准也得蒙一个上去，错了也比空好，同时标待处理**。

规则不是拍脑袋，是从全库 1502 条已读出的种次号统计出来的：
  · 中间位**从来没有出现过字母** → 中间必数字
  · 末位真当过字母的只有 A/C/B/F/D/E（+ 现场核出的 H/L）；
    O I S Z G T Q **一次都没有** → 这些必须换回数字
  · 首位**从来不是 O 或 I**（各 0 次）→ 首位 `0` 蒙 D、`1` 蒙 L，不蒙 O/I

跑法：`python tests/test_cutter_guess.py`（纯函数，不加载模型）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.infrastructure.recognizer.engine import rules as R
from booksync.core.infrastructure.recognizer.spine import parse as P


def test_spine_repairs_real_cases():
    """现场那五本（真值已用原图肉眼核过）。"""
    cases = {
        "JOOOL": "J000L",
        "JOOOB": "J000B",
        "JOOOH": "J000H",
        "JO00H": "J000H",
        "JO0OB": "J000B",
    }
    for src, want in cases.items():
        got = P.repair_cutter_digits(src, "I")
        assert got == want, f"{src} → {got}，应为 {want}"


def test_spine_head_digit_picks_by_frequency():
    """首位是数字时按实测频率蒙：0→D、1→L（O/I 从没当过首位）。"""
    assert P.repair_cutter_digits("0705-3", "I") == "D705-3"
    assert P.repair_cutter_digits("1690", "I") == "L690"
    assert P.repair_cutter_digits("2726", "I") == "Z726"
    assert P.repair_cutter_digits("5479", "I") == "S479"
    # 蒙出来的正好是本面主类时，要避开（种次号不以主类开头）
    assert P.repair_cutter_digits("0705-3", "D") == "O705-3"


def test_spine_tail_letter_rules():
    """末位：真当过字母的保留，数字形近的换回数字。"""
    assert P.repair_cutter_digits("JOOO", "I") == "J000"     # 末位 O → 0
    assert P.repair_cutter_digits("JOOOA", "I") == "J000A"  # A 是真尾字母
    assert P.repair_cutter_digits("JOOOB", "I") == "J000B"
    assert P.repair_cutter_digits("JOOOL", "I") == "J000L"


def test_spine_refuses_junk():
    """完全不像号的文字，不许蒙（否则整格几十本假号）。"""
    for junk in ["玖月晞著", "生长", "消书", "(2)", "1247.57", "57", "J", ""]:
        assert P.repair_cutter_digits(junk, "I") is None, junk
    # 已经合法的号不修（它是分类号的地盘）
    assert P.repair_cutter_digits("H958", "I") is None
    assert P.repair_cutter_digits("I247.57", "I") is None


def test_parse_marks_guess():
    """蒙出来的号必须带 cutter_guessed_from（界面据此标待确认）。"""
    toks = [P.Tok("I247.57", 1.0, 30), P.Tok("JOOOL", 0.98, 30)]
    p = P.parse(toks, "I")
    assert p.cls == "I247.57"
    assert p.cutter == "J000L"
    assert p.cutter_guessed_from == "JOOOL", p.cutter_guessed_from

    # 真读到的号不带标记
    p2 = P.parse([P.Tok("I247.57", 1.0, 30), P.Tok("H958", 1.0, 30)], "I")
    assert p2.cutter == "H958" and p2.cutter_guessed_from is None

    # 同一本书里"真读到的"永远赢过"蒙的"
    p3 = P.parse([P.Tok("I247.57", 1.0, 30), P.Tok("JOOOL", 0.99, 30),
                  P.Tok("H958", 0.40, 30)], "I")
    assert p3.cutter == "H958" and p3.cutter_guessed_from is None


def test_parse_splits_glued_tail():
    """号被书名/出版社吞进尾巴时要能切出来（实测两本整本无号就是这个）。"""
    assert P.split_tokens(["北京十月文J170"]) == ["北京十月文", "J170"]
    assert P.split_tokens(["北京出1247.57"]) == ["北京出", "1247.57"]
    # 普通中文不许被切
    assert P.split_tokens(["消书"]) == ["消书"]
    assert P.split_tokens(["中国工人3177"]) == ["中国工人3177"]


def test_real_engine_same_rules():
    """real 引擎（整带直读）用同一套规则，别两套实现跑偏。"""
    assert R.repair_cutter_digits("JOOOL", "I") == "J000L"
    assert R.repair_cutter_digits("JOOOB", "I") == "J000B"
    assert R.repair_cutter_digits("0705-3", "I") == "D705-3"
    assert R.repair_cutter_digits("玖月晞著", "I") is None


def main():
    tests = [test_spine_repairs_real_cases, test_spine_head_digit_picks_by_frequency,
             test_spine_tail_letter_rules, test_spine_refuses_junk,
             test_parse_marks_guess, test_parse_splits_glued_tail,
             test_real_engine_same_rules]
    for t in tests:
        t()
        print("  ✓", t.__name__)
    print("OK · %d 条「猜种次号」规则通过" % len(tests))


if __name__ == "__main__":
    main()
