# -*- coding: utf-8 -*-
"""按索书号从馆藏清单反查题名（基础设施层：只管读表建索引，判定规则在 domain）。

**用哪份表**：`4层I类馆藏33781册.xlsx`（全量，**含借出**），不是对账用的「在馆」33547 册。
两者差 234 册 = 借出的书 —— 对账不能把借出算成"缺"，但**查书名恰恰需要它们**。

**为什么不复用 `XlsxCatalog`**：那个类是为对账建索引的，只收「架位号」能解析成
`25架A面` 的行；架位号空着或格式不对的册会被整条丢掉。实测 `I247.57/Z333A`
（《歌利亚的头颅》）就是这么丢的 —— 书在表里，书架号查不到。查书名不需要面号，
所以这里直接读 xlsx，不做那层过滤。

查法两级，逐级降级：

1. `(索书号, 卷次)` 精确命中 —— 最可靠。同一号下的分卷是不同的书
   （`I247.58/F425A` 表里有 42 卷，`(27)` 对应《剑来.27.…》）。
2. 这个索书号在表里**只有一个题名** —— 才用（多卷书只入藏一卷时就是这种）。
3. 其余（一号多名、又没卷次可对）返回 None：界面继续用识别原文，绝不猜。
"""
import logging
import re
from pathlib import Path
from typing import Dict, Optional, Set, Tuple

from ...domain.stocktake.model.title_text import norm_vol, split_call

_SPACES = re.compile(r"\s+")


def _vol_no(vols) -> int:
    """一批卷次里最小的那个数字，用来给多卷书的候选排顺序。

    `(1)` 排在 `(2)` 前面；`(10)` 不能被排到 `(2)` 前面（所以按数字不按字符串）；
    一个卷次都没有的排到最后。
    """
    nums = []
    for v in vols:
        m = re.search(r"(\d+)", str(v or ""))
        if m:
            nums.append(int(m.group(1)))
    return min(nums) if nums else 10 ** 6

__all__ = ["TitleIndex", "split_call", "norm_vol"]


class TitleIndex:
    """`ITitleLookupPort` 的实现。懒加载：第一次查询时才读表（7MB，约 1 秒）。"""

    def __init__(self, xlsx):
        self.path = Path(xlsx)
        self._exact: Optional[Dict[Tuple[str, str], str]] = None
        self._bare: Optional[Dict[str, str]] = None
        self._ambiguous: Set[Tuple[str, str]] = set()
        self._multi: Optional[Dict[str, Tuple[str, ...]]] = None

    # ── 对外 ──

    def title_of(self, call_no, volume=None) -> Optional[str]:
        """索书号（可带卷次）+ 卷次 → 题名。查不到、有歧义都返回 None。"""
        base, vol_in_call = split_call(call_no)
        if not base:
            return None
        vol = norm_vol(volume) or vol_in_call
        self._load()
        if vol:
            hit = self._exact.get((base, vol))
            if hit:
                return hit
        return self._bare.get(base)

    def variants(self, call_no) -> Tuple[str, ...]:
        """这个索书号在清单里对应**多个**题名时，把它们都列出来（否则空）。

        为什么需要：架上一套书常常只读到 `I247.59/L520`、卷次没读出来，
        而那一条号底下是 5 卷不同的书（画中消失 / 水中消失 / …）。
        `title_of` 对这种「一号多名 + 没卷次」按规矩返回 None（不猜哪一卷），
        界面就只剩一片空白 —— 人会以为清单里没有这本书。
        这里不猜，只把候选摆出来，让人照着书标自己认。
        """
        base, _vol = split_call(call_no)
        if not base:
            return ()
        self._load()
        return self._multi.get(base, ())

    def title_of_parts(self, cls, cutter, volume=None) -> Optional[str]:
        """分类号 + 种次号分开给的时候用（识别结果就是分开存的）。"""
        if not cls or not cutter:
            return None
        return self.title_of(f"{cls}/{cutter}", volume)

    def stats(self) -> dict:
        self._load()
        return {
            "source": self.path.name,
            "exact": len(self._exact),
            "bare": len(self._bare),
            "ambiguous": len(self._ambiguous),
        }

    # ── 内部 ──

    def _load(self):
        if self._exact is not None:
            return
        exact: Dict[Tuple[str, str], str] = {}
        by_base: Dict[str, Dict[str, Set[str]]] = {}
        bad: Set[Tuple[str, str]] = set()

        try:
            if self.path.exists():
                from python_calamine import CalamineWorkbook

                wb = CalamineWorkbook.from_path(str(self.path))
                rows = wb.get_sheet_by_name(wb.sheet_names[0]).to_python()
                head = [str(c).strip() if c is not None else "" for c in rows[0]]
                idx = {h: i for i, h in enumerate(head)}
                i_call, i_title = idx.get("索书号"), idx.get("题名")
                if i_call is None or i_title is None:
                    raise RuntimeError(
                        f"{self.path.name} 缺少『索书号』或『题名』列，实际表头：{head[:12]}")

                for r in rows[1:]:
                    if i_call >= len(r) or i_title >= len(r):
                        continue
                    base, vol = split_call(r[i_call])
                    title = _SPACES.sub(" ", str(r[i_title] or "").strip())
                    if not base or not title:
                        continue
                    by_base.setdefault(base, {}).setdefault(title, set()).add(vol)
                    key = (base, vol)
                    old = exact.get(key)
                    if old is None:
                        exact[key] = title
                    elif old != title:
                        bad.add(key)          # 同一个（号,卷）两个题名：不猜
        except Exception as e:                # noqa: BLE001
            # 表坏了 / 换了版本 / 拷错文件：**降级，不许把复核页整页拖成 500**。
            # 置空而不是留着 None —— 留着 None 会让每个请求都重新读一次、再抛一次
            # （实测坏文件：stats() 抛、title_of() 抛、第二次调用照旧抛）。
            # 调用方拿到的都是 None，界面继续显示识别原文，和 main.py 启动日志的承诺一致。
            logging.getLogger("booksync").warning(
                "题名索引建不起来（书名只能用识别结果）：%s", e)
            self._exact, self._bare, self._ambiguous, self._multi = {}, {}, set(), {}
            return

        for k in bad:
            exact.pop(k, None)

        self._exact = exact
        self._ambiguous = bad
        # 只有"这个索书号在表里只有一个题名"时，才允许不带卷次查
        self._bare = {b: next(iter(td)) for b, td in by_base.items() if len(td) == 1}
        # 一号多题名（多卷本）：不猜是哪一卷，但把候选**按卷序**排好留给界面显示。
        # 不能按题名字符串排 —— `I247.59/L520` 那样排出来是「人间/梦中/歌中/水中/画中」，
        # 和架上的 (1)(2)(3)(4)(5) 对不上，人照着点会点错卷。
        self._multi = {
            b: tuple(sorted(td, key=lambda t: (_vol_no(td[t]), t)))
            for b, td in by_base.items() if len(td) > 1
        }
