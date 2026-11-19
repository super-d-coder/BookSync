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
        self._by_base: Dict[str, Tuple[Tuple[str, str], ...]] = {}
        self._by_class: Dict[str, Tuple[Tuple[str, str, str], ...]] = {}

    # ── 对外 ──

    def resolve(self, *, call_no=None, cls=None, cutter=None,
                volume=None, ocr_title=None) -> Tuple[Optional[str], str]:
        """查书名。返回 `(题名, how)`，按主人 2026-11-16 定的四条规则：

        | 情形 | 做法 | how |
        |---|---|---|
        | 号命中（唯一题名 / 号+卷次精确） | 直接用，**不考虑卷次** | `exact` |
        | 一号多卷、**没读到卷次** | 用读到的书名在该号所有卷里**推举最像的一卷** | `picked` |
        | **缺种次号**（只有分类号） | 用读到的书名在该分类号下所有号里**推举最像的** | `picked_class` |
        | 需要推举却没读到书名 | 不猜，交给界面说"没读到书名" | `no_title` |
        | 清单里没有这个号 | 不猜，界面说"没查到索书号" | `missing` |

        "推举"就一定给一个（哪怕相似度很低）：主人明确要求"必须推举出来一个"，
        总比空着强；但**相似度为 0（没读到书名）时绝不推**。
        """
        self._load()
        from ...domain.stocktake.model.title_text import title_score

        # ① 缺种次号：只有分类号
        if (not cutter) and cls:
            rows = self._by_class.get(str(cls).strip().upper(), ())
            if not rows:
                return None, "missing"
            if not (ocr_title or "").strip():
                return None, "no_title"
            best = max(rows, key=lambda r: title_score(ocr_title, r[2]))
            return best[2], "picked_class"

        base, vol_in_call = split_call(call_no if call_no else f"{cls}/{cutter}")
        if not base:
            return None, "missing"
        vol = norm_vol(volume) or vol_in_call

        # ② 号+卷次精确命中
        if vol:
            hit = self._exact.get((base, vol))
            if hit:
                return hit, "exact"

        # ③ 这个号在清单里只有一个题名 → 直接用，**不看卷次**
        one = self._bare.get(base)
        if one:
            return one, "exact"

        # ④ 一号多卷：用读到的书名推举
        cands = self._by_base.get(base, ())
        if not cands:
            return None, "missing"
        # ★ 先看该号下**没有卷次**的那一条 —— 那是"这一种书本身"。
        # 实测 `I712.45/S592F` 底下同时挂着：《迦梨之歌》（无卷次，单本）
        # + 《极地恶灵》(2)1(2)2 + 《珠穆朗玛之魔》(3)1(3)2(3)3。
        # 读到的号没有卷次时，唯一正确的答案就是那个"无卷次"的条目；
        # 以前的实现直接跳到"按书名推举"，没读到书名就退回候选第一条，
        # 于是把《迦梨之歌》显示成了《极地恶灵》（2026-11-16 现场发现）。
        solo = [t for v, t in cands if not v]
        if not vol and solo:
            if len(solo) == 1:
                return solo[0], "exact"
            if (ocr_title or "").strip():
                return max(solo, key=lambda s: title_score(ocr_title, s)), "picked"
            return None, "no_title"
        if not (ocr_title or "").strip():
            return None, "no_title"
        best = max(cands, key=lambda vt: title_score(ocr_title, vt[1]))
        return best[1], "picked"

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
            "classes": len(self._by_class),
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
            self._by_base, self._by_class = {}, {}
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
        # 「号 → [(卷次, 题名)]」和「分类号 → [(号, 卷次, 题名)]」：
        # 前者给"一号多卷、没读到卷次"时按书名推举（2026-11-16 主人定），
        # 后者给"只读到分类号、缺种次号"时在整段里推举。
        self._by_base = {
            b: tuple(sorted(((v, t) for t, vs in td.items() for v in (vs or {""})),
                            key=lambda vt: (_vol_no(vt[0]), vt[1])))
            for b, td in by_base.items()
        }
        by_class: Dict[str, list] = {}
        for b, td in by_base.items():
            cls = b.split("/", 1)[0]
            for t, vs in td.items():
                for v in (vs or {""}):
                    by_class.setdefault(cls, []).append((b, v, t))
        self._by_class = {c: tuple(sorted(rows, key=lambda r: (r[0], _vol_no(r[1]), r[2])))
                          for c, rows in by_class.items()}
