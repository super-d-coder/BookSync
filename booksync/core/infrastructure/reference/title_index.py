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
# 比书名时先去掉标点空白：`庆余年.II.人在京都` → `庆余年II人在京都`
_PUNCT = set(" \t\r\n·,，.。:：;；!！?？\"'“”‘’()（）[]【】<>《》-/\\_—…")

GUESS_FLOOR = 0.2
"""推断题名的地板：碎片与题名至少要有这个相似度。

实测：书脊碎片与任何题名零重合的（`XE`、`2A`、`19/1:34`），硬配等于随机给一本书；
而《庆余年》那种"作者+书名"粘连的碎片在 0.27~0.38。
"""


def _compact(s) -> str:
    return "".join(ch for ch in str(s or "") if ch not in _PUNCT).upper()


def _author_core(author: str) -> str:
    """`猫腻著` → `猫腻`：去掉责任者末尾的著作方式。"""
    a = _compact(author)
    for suf in ("编著", "主编", "著", "编", "译", "等"):
        if a.endswith(suf):
            return a[: -len(suf)]
    return a


def _is_subseq(short: str, long: str) -> bool:
    """short 的字符按顺序出现在 long 里（不要求连续）—— 认丢字的书脊。"""
    it = iter(long)
    return all(ch in it for ch in short)


def _plausible_hint(hint: str) -> bool:
    """这串碎片有没有资格配书名：至少 2 个汉字，或够长。

    `2A`、`XE` 这种是书脊杂字，拿去配任何题名都是随机中一个（实测 `2A` → 《小酒馆.2》）。
    """
    t = str(hint or "").strip()
    if not t:
        return False
    cjk = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
    return cjk >= 2 or len(t) >= 4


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
        # 推断用的索引：题名压平、作者名一起存好（一类两千多条，不能每次重算）
        self._by_base_titles: Dict[str, Set[str]] = {}
        self._by_cls: Dict[str, Set[Tuple[str, str, str, str]]] = {}
        self._by_cls_vol: Dict[Tuple[str, str], Set[Tuple[str, str, str, str]]] = {}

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
        else:
            # 同 title_pick：不带卷次也要能命中清单里「无卷次」那条（补录时同样适用）
            hit = self._exact.get((base, ""))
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

    # ── 推断题名（书名列只出清单题名，识别原文只作对照） ──

    def title_exact(self, call_no, volume=None) -> Optional[str]:
        """只认（索书号 + 卷次）精确命中；没有卷次不算。"""
        base, vol_in_call = split_call(call_no)
        if not base:
            return None
        vol = norm_vol(volume) or vol_in_call
        if not vol:
            return None
        self._load()
        return self._exact.get((base, vol))

    def title_pick(self, call_no, volume=None, hint=None):
        """书名列只出清单题名：唯一直查、多个用识别原文匹配。

        顺序：①（号,卷）精确命中 → ② 这个号只有一本 → ③ 识别原文尾部卷号
        （「魔幻侦探系列2」→ (2)）→ ④ 读到书名就按相似度**取最大**（不比阈值、
        并列取第一个）→ ⑤ 一点书名都没读到 → None。
        **绝不下沉到按分类号**。

        返回 `(题名, 是否靠匹配得来, 原因)`。原因三种，必须和「没查到」分开：

        - `matched`：命中（含精确/唯一/卷号/相似度）；
        - `no_hint`：号对上了，但**识别没读到书名** —— 界面该提示"未读到书名"；
        - `no_catalog`：清单里**根本没有这个号**（或号不全）—— 界面该说"书目库无此号"。

        2026-11-08 主人定：不再"相似度不到 0.5 就取第一个" —— 那等于凭空挑一本
        （`I247.59/L520` 会稳定错成「人间消失」）。有书名就取最像的，没书名就说没读到。
        """
        base, vol_in_call = split_call(call_no)
        if not base:
            return None, False, "no_catalog"
        vol = norm_vol(volume) or vol_in_call
        self._load()
        if vol:
            hit = self._exact.get((base, vol))
            if hit:
                return hit, False, "matched"
        else:
            # 2026-11-09 主人定：**号（不带卷次）能直接命中清单里「无卷次」那条，
            # 就算反查成功**。清单里"没有卷次"本身就是一条独立记录
            # （`I712.45/S177` → 《光年》，同号的 `(3)` 才是《这一切》），
            # 原来 `if vol:` 把它整条跳过，于是界面只能报"未读到书名"。
            # 全库实测：2171 条有号的读数里 68 条落到 no_hint，这一条能救回 28 条。
            hit = self._exact.get((base, ""))
            if hit:
                return hit, False, "matched"
        titles = self._by_base_titles.get(base)
        if not titles:
            return None, False, "no_catalog"
        if len(titles) == 1:
            return next(iter(titles)), False, "matched"
        # ① 书脊尾巴常带卷号，而卷次那一列是空的 —— 能对上 (N) 就直接用
        m = re.search(r"[系列第]?\s*(\d{1,2})\s*$", str(hint or ""))
        if m:
            hit = self._exact.get((base, "(%d)" % int(m.group(1))))
            if hit:
                return hit, False, "matched"
        # ② 读到书名：取最像的一本。**不看阈值** —— 只要最大就用；
        #    并列时 sorted 保证顺序稳定，先出现的留着（`>` 不替换）。
        a = _compact(hint or "")
        if not a:
            return None, False, "no_hint"
        import difflib
        best, best_r = None, -1.0
        for t in sorted(titles):
            b = _compact(t)
            if not b:
                continue
            r = 1.0 if (a in b or b in a) else difflib.SequenceMatcher(None, a, b).ratio()
            if r > best_r:
                best, best_r = t, r
        if best is not None:
            return best, True, "matched"
        return None, False, "no_hint"

    def title_guess(self, cls, volume, hint):
        """同类号 + 同卷次的候选里，按书名碎片挑最像的一本（没读到种次号时用）。"""
        if not cls or not volume or not _plausible_hint(hint):
            return None
        key = (str(cls).strip().upper(), norm_vol(volume))
        self._load()
        cands = self._by_cls_vol.get(key) or ()
        if not cands:
            return None
        import difflib
        a = _compact(hint)
        scored = []
        for base, title, b, core in cands:
            if not b:
                continue
            r = 1.0 if (a in b or b in a) else difflib.SequenceMatcher(None, a, b).ratio()
            if core and a.startswith(core) and len(a) > len(core):
                rest = a[len(core):]
                for p in ("编著", "著", "编", "译"):
                    if rest.startswith(p) and len(rest) > len(p):
                        rest = rest[len(p):]
                        break
                if rest in b or b in rest:
                    r = max(r, 1.0)
                elif len(rest) >= 2 and _is_subseq(rest, b):
                    r = max(r, 0.9)
                else:
                    r = max(r, difflib.SequenceMatcher(None, rest, b).ratio())
            scored.append((r, title, base))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        best = scored[0]
        if best[0] < GUESS_FLOOR:
            return None
        return best[1], best[2], round(best[0], 2)

    def title_by_class(self, cls, hint):
        """只剩分类号时（种次号、卷次都没读到）：在这一类的题名里按书名挑一个。

        一类可能有两千多个题名，所以地板同样 0.2；碎片是杂字（`2A`/`XE`）就不给。
        """
        if not cls or not _plausible_hint(hint):
            return None
        self._load()
        cands = self._by_cls.get(str(cls).strip().upper()) or ()
        if not cands:
            return None
        import difflib
        a = _compact(hint)
        scored = []
        for base, title, b, core in cands:
            if not b:
                continue
            r = 1.0 if (a in b or b in a) else difflib.SequenceMatcher(None, a, b).ratio()
            if core and a.startswith(core) and len(a) > len(core):
                rest = a[len(core):]
                for p in ("编著", "著", "编", "译"):
                    if rest.startswith(p) and len(rest) > len(p):
                        rest = rest[len(p):]
                        break
                if rest in b or b in rest:
                    r = max(r, 1.0)
                elif len(rest) >= 2 and _is_subseq(rest, b):
                    r = max(r, 0.9)
                else:
                    r = max(r, difflib.SequenceMatcher(None, rest, b).ratio())
            scored.append((r, title, base))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        best = scored[0]
        if best[0] < GUESS_FLOOR:
            return None
        return best[1], best[2], round(best[0], 2)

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
        by_cls: Dict[str, Set[Tuple[str, str, str, str]]] = {}
        by_base_titles: Dict[str, Set[str]] = {}
        by_cls_vol: Dict[Tuple[str, str], Set[Tuple[str, str, str, str]]] = {}

        try:
            if self.path.exists():
                from python_calamine import CalamineWorkbook

                wb = CalamineWorkbook.from_path(str(self.path))
                rows = wb.get_sheet_by_name(wb.sheet_names[0]).to_python()
                head = [str(c).strip() if c is not None else "" for c in rows[0]]
                idx = {h: i for i, h in enumerate(head)}
                i_call, i_title = idx.get("索书号"), idx.get("题名")
                i_author = idx.get("责任者")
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
                    # 推断索引：分类号 = 斜杠前那段；作者去掉"著/编/译"
                    cls = base.split("/", 1)[0]
                    author = ""
                    if i_author is not None and i_author < len(r):
                        author = _SPACES.sub(" ", str(r[i_author] or "").strip())
                    item = (base, title, _compact(title), _author_core(author))
                    by_cls.setdefault(cls, set()).add(item)
                    by_base_titles.setdefault(base, set()).add(title)
                    if vol:
                        by_cls_vol.setdefault((cls, vol), set()).add(item)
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
            self._by_base_titles, self._by_cls, self._by_cls_vol = {}, {}, {}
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
        self._by_base_titles = by_base_titles
        self._by_cls = by_cls
        self._by_cls_vol = by_cls_vol
