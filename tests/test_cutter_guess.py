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


def test_two_tail_letters():
    """馆藏真号有两位尾字母（2026-11-08，11248 条全表统计出 92 条）。"""
    assert P.as_cutter("H895AB", "I") == "H895AB"
    assert P.as_cutter("S527CP", "I") == "S527CP"
    assert P.as_cutter("R961BE-2", "I") == "R961BE-2"
    p = P.parse([P.Tok("I565.44", 1.0, 30), P.Tok("H895AB", 1.0, 30)], "I")
    assert p.cutter == "H895AB" and p.cutter_guessed_from is None


def test_volume_never_leaks_into_cutter():
    """册次读成多块、分数不齐时，不许漏成裸 `1` 再补成 `H1`（现场 1927）。"""
    toks = [P.Tok("I565.44", 1.0, 30), P.Tok("H895AB", 1.0, 30),
            P.Tok("(1)", 0.999, 30), P.Tok("(1)", 0.998, 30)]
    p = P.parse(toks, "I", head_hint="H")
    assert p.cls == "I565.44"
    assert p.cutter == "H895AB", p.cutter
    assert p.volume == "(1)"
    assert p.cutter_guessed_from is None
    # 1 位裸数字永远不补；2 位仍按原规则补（真号 J57 那种）
    assert P.repair_cutter_digits("1", "I", "H") is None
    assert P.repair_cutter_digits("57", "I", "J") == "J57"


def test_four_digit_replaces_head_not_prepends():
    """4 位纯数字 = 首位字母被读成数字，要**替换**不是拼接（25A-1-2 obs 2021）。

    原文 `7453`，本格全是 Z 开头 → 真号 `Z453`；旧逻辑拼成 `Z7453`（多一位，
    排序直接错位）。2~3 位仍是「首位丢了」→ 拼接。
    """
    assert P.repair_cutter_digits("7453", "I", "Z") == "Z453"
    assert P.repair_cutter_digits("2354", "I", "Z") == "Z354"
    # 2~3 位拼接（真号 J57 / Z453）
    assert P.repair_cutter_digits("57", "I", "J") == "J57"
    assert P.repair_cutter_digits("453", "I", "Z") == "Z453"
    # 1 位不猜
    assert P.repair_cutter_digits("1", "I", "Z") is None


def test_candidate_table_matches_engine():
    """domain 的「候选」表和引擎的「解析」表必须是同一张。

    两条路各有一份：解析决定采用哪个号，候选只负责列给人点。表一旦漂移，
    人点出来的候选和系统认的号就会打架（`1243→L243` 一边对一边错）。
    """
    from booksync.core.domain.stocktake.model import title_text as T
    assert T._DIGIT_TO_HEAD == P.DIGIT_TO_HEAD
    # 候选是**修好之后**再给出去，绝不把 `1243` 原样列出来
    assert T.cutter_candidates(["1243", "12475", "1247.59", "著", "(1)"]) == ["L243", "L2475"]


def test_glued_cutter_extracted():
    """号被出版社名粘住时，能从段内捞出来（2026-11-09，32A-3-2 第 12 本）。

    书标上出版社小字和号印在同一竖列，OCR 把两段并成一个检测框 →
    `海南S177社`。同一本的另一复本却读成独立的 `S177`，所以这不是裁错，
    是检测分块不稳定（放大/旋转/窄裁实测都分不开，见 HANDOFF §6）。
    """
    from booksync.core.domain.stocktake.model import title_text as T
    assert T.cutter_in_glued("海南S177社") == ("S177",)
    assert T.cutter_in_glued("北京十月文J170社") == ("J170",)
    assert T.cutter_in_glued("北系十H969") == ("H969",)
    # 不含中文的段一律不捞 —— 否则 `I712.45` 会被抠成 `I712` 冒充种次号
    assert T.cutter_in_glued("I712.45") == ()
    assert T.cutter_in_glued("1712.45") == ()
    assert T.cutter_in_glued("I1 That Is") == ()
    assert T.cutter_in_glued("S215A") == ()


def test_glued_pick_nearest():
    """捞出来还得和同格已有的号比一遍：同分类号、出现次数多的优先。"""
    from booksync.core.domain.stocktake.model import title_text as T
    # obs 2410 那次：段里同时有 S177（本格 3 本都是）和隔壁的 S215A（1 本）
    pool = {"S177": (3, 3), "S215A": (1, 0), "J170": (2, 0)}
    assert T.pick_nearest(("S177", "S215A"), pool) == "S177"
    # 一个都对不上、编辑距离又远 → 不填（凭空造号比空着糟）
    assert T.pick_nearest(("Z999",), pool) is None
    # 差一个字符、且本格有这个号 → 认
    assert T.pick_nearest(("S17A",), {"S177": (2, 2)}) == "S17A"


def test_real_engine_same_rules():
    """real 引擎（整带直读）用同一套规则，别两套实现跑偏。"""
    assert R.repair_cutter_digits("JOOOL", "I") == "J000L"
    assert R.repair_cutter_digits("JOOOB", "I") == "J000B"
    assert R.repair_cutter_digits("0705-3", "I") == "D705-3"
    assert R.repair_cutter_digits("玖月晞著", "I") is None
    # 两位尾字母两边都得认（2026-11-08，馆藏 92 条实测）
    assert R.looks_like_cutter("H895AB") and R.looks_like_cutter("R961BE-2")
    assert P.as_cutter("H895AB", "I") == "H895AB"


def main():
    tests = [test_spine_repairs_real_cases, test_spine_head_digit_picks_by_frequency,
             test_spine_tail_letter_rules, test_spine_refuses_junk,
             test_parse_marks_guess, test_parse_splits_glued_tail,
             test_two_tail_letters, test_volume_never_leaks_into_cutter,
             test_four_digit_replaces_head_not_prepends,
             test_candidate_table_matches_engine,
             test_glued_cutter_extracted, test_glued_pick_nearest,
             test_real_engine_same_rules]
    for t in tests:
        t()
        print("  ✓", t.__name__)
    print("OK · %d 条「猜种次号」规则通过" % len(tests))


if __name__ == "__main__":
    main()
