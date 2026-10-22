# -*- coding: utf-8 -*-
"""任务书 §任务C 指定的 7 个顺序关系（锁死，不许删）+ 若干规则回归。

运行：.venv/bin/python -m pytest tests/test_sort_key.py -v
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reader2.rules import sort_key  # noqa: E402


def lt(a, b):
    assert sort_key(a) < sort_key(b), f"要求 {a} < {b}，实际相反或相等"


# ── 任务书指定的 7 个断言 ──────────────────────────────────────

def test_1_same_cls_compare_cutter():
    lt("J218.2/F532", "J218.2/L502A")      # 同分类号比种次号


def test_2_decimal_by_magnitude():
    lt("J292.1", "J292.11")                # 小数按大小


def test_3_short_before_long():
    lt("J8", "J80")                        # 短串在前（最不确定的一条）


def test_4_subdivision_after_base():
    lt("J218.7/C674A", "J218.7-43/F292")   # 复分号排同类号之后


def test_5_no_dot_first():
    lt("J652/X506", "J652.1/D582")         # 无小圆点在前


def test_6_class_hierarchy():
    lt("J623.26-62/J523", "J632.31/L747")  # 分类号层级


def test_7_bug_counterexample():
    lt("J722.5", "J80")                    # 现在 bug 的直接反例（int 比较判反）


# ── 规则文档里的其余关系（回归保护）───────────────────────────

def test_digitwise_not_numeric():
    lt("H314", "H32")                      # 逐位比较，不是按数值


def test_dash_before_zero():
    lt("F-53", "F0")                       # 总论复分号排 0 之前（本地馆口径）
    lt("O4-09", "O4-1")
    lt("O4-1", "O4-33")


def test_symbol_order():
    lt("J237", "J237(516)")                # 无符号 < (国家)
    lt("K825.72", "K825.72=49")            # 无符号 < =时代
    lt("J8", "J8-43")
    lt("J8-43", "J80")                     # - 排在数字之前


def test_latin_suffix_after_plain():
    lt("TP311.138", "TP311.138DB")         # 带拉丁字母排无字母之后


def test_decimal_fraction():
    lt("I247.5", "I247.57")


def test_cutter_edition_number():
    lt("O172/5-2", "O172/5-3")             # 版本区分号按其后数字
    lt("O172/5-2", "O172/5-10")            # 后缀数字按数值（非逐位）


def test_volume_stripped():
    # 册次 (1)(2) 不参与排序：复本判为相等
    assert sort_key("J657.32/Z332 (1)") == sort_key("J657.32/Z332(2)")


def test_empty_sorts_last():
    assert sort_key("") > sort_key("Z999/Z999")
    assert sort_key(None) > sort_key("A1")


# ── 真值序列单调性：违例必须恰好 1 处（seq29→30 的真实错架）──

def test_truth_monotonic_one_violation():
    from reader2.report import check_monotonic
    truth = json.loads(
        (ROOT / "data/truth/34B-5-2.export.json").read_text(encoding="utf-8"))
    records = [{"x": b["seq"], "cls": b["call_no"].split("/")[0],
                "call_no": b["call_no"]} for b in truth["books"]]
    bad = check_monotonic(records)
    assert len(bad) == 1, f"真值序列违例应为 1 处，实际 {len(bad)}: {bad}"
    assert bad[0]["prev"] == "J80/R571" and bad[0]["here"] == "J8/Y764"
