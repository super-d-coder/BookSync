# -*- coding: utf-8 -*-
"""书名反查的四条规则（2026-11-16 主人定），逐条钉住。

| 情形 | 做法 |
|---|---|
| ① 号命中（唯一题名 / 号+卷次精确） | 直接用，**不考虑卷次** |
| ② 一号多卷、没读到卷次 | 用读到的书名在该号所有卷里**推举最像的一卷** |
| ③ 缺种次号（只有分类号） | 用读到的书名在该分类号下所有号里**推举** |
| ④ 清单里没这个号 | 不猜 → 界面显示「没查到索书号」 |
| （②③ 需要推举却没读到书名） | 不猜 → 界面显示「没读到书名」 |

跑法：`python tests/test_title_rules.py`（读 data/reference 的馆藏表，约 1 秒，不碰现场数据）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.app.settings import TITLE_XLSX          # noqa: E402
from booksync.core.infrastructure.reference.title_index import TitleIndex  # noqa: E402

T = None


def t():
    global T
    if T is None:
        T = TitleIndex(TITLE_XLSX)
    return T


def test_exact_wins_and_ignores_volume():
    """① 号+卷次命中就用它；该号只有一个题名时，卷次读到什么都用那一个。"""
    assert t().resolve(call_no="I247.5/Y055", volume="(4)") == ("黑道的克星", "exact")
    # 只有一个题名的号：卷次给什么都不影响（不看卷次）
    assert t().resolve(call_no="I247.57/J770", volume="(99)") == ("银杏树之恋", "exact")
    assert t().resolve(call_no="I247.57/J770") == ("银杏树之恋", "exact")


def test_volume_less_entry_wins():
    """① 读到号、没读到卷次，而清单里这个号下有一条「没有卷次」的 —— 就是它。

    实测 `I712.45/S592F` 底下同时有：《迦梨之歌》（单本，无卷次）
    + 《极地恶灵》(2)1(2)2 + 《珠穆朗玛之魔》(3)1(3)2(3)3。
    书读到的号没卷次 → 答案只能是《迦梨之歌》；
    旧实现跳到"按书名推举"，没读到书名又退回候选第一条，显示成了《极地恶灵》。
    """
    assert t().resolve(call_no="I712.45/S592F") == ("迦梨之歌", "exact")
    # 同一号读到卷次时，按卷次精确命中
    assert t().resolve(call_no="I712.45/S592F", volume="(2)1") == ("极地恶灵", "exact")
    assert t().resolve(call_no="I712.45/S592F", volume="(3)2") == ("珠穆朗玛之魔", "exact")


def test_pick_volume_by_read_title():
    """② 一号多卷、没读到卷次 → 按读到的书名推举一卷（必须给一个）。"""
    got, how = t().resolve(call_no="I247.58/F425A", ocr_title="剑来27风雪夜归人")
    assert how == "picked" and got and "27" in got, (got, how)
    # 书名完全不像任何一卷时，也必须推一个（主人："必须推举出来一个"）
    got2, how2 = t().resolve(call_no="I247.58/F425A", ocr_title="完全不相干的书名")
    assert how2 == "picked" and got2, (got2, how2)


def test_no_title_does_not_guess():
    """②③ 需要推举但没读到书名 → 只报 no_title，并把候选留给界面。"""
    got, how = t().resolve(call_no="I247.58/F425A", ocr_title="")
    assert got is None and how == "no_title"
    assert len(t().variants("I247.58/F425A")) > 1, "多卷书应给出候选"


def test_pick_by_class_when_cutter_missing():
    """③ 缺种次号 → 在该分类号下所有号里按书名推举。"""
    got, how = t().resolve(cls="I561.33", cutter="", ocr_title="泰特斯·安德洛尼克斯")
    assert how == "picked_class" and got, (got, how)
    # 缺号又缺书名 → 不猜
    assert t().resolve(cls="I561.33", cutter="", ocr_title="") == (None, "no_title")


def test_missing_call_no():
    """④ 清单里没有这个号 → missing（界面说「没查到索书号」）。"""
    assert t().resolve(call_no="I999.99/X999", ocr_title="随便") == (None, "missing")
    assert t().resolve(cls="Z999", cutter="", ocr_title="随便") == (None, "missing")


def main():
    for fn in (test_exact_wins_and_ignores_volume, test_volume_less_entry_wins,
               test_pick_volume_by_read_title,
               test_no_title_does_not_guess, test_pick_by_class_when_cutter_missing,
               test_missing_call_no):
        fn()
        print("  ✓", fn.__name__)
    print("OK · 书名反查四条规则通过")


if __name__ == "__main__":
    main()
