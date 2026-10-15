# -*- coding: utf-8 -*-
"""书名结构化：从书脊带的混排文本里把「书名」分离出来。

【问题】书脊上不只印书名，还有系列名 / 作者 / 出版社，OCR 全都读出来、
按 x 拼成一整串（如 `中国国粹艺术读本刘晓真○著`，真值书名《秧歌》
其实就混在里面）。直接拿整串去严格匹配书名，实测只有 41% 命中。

【可用的两个信号】
  ① **字号**：书名几乎总是书脊上印得最大的文字。旋转 90° 后一条文本行的
    「行高」正好等于原竖排文字的「字号」（scan.Hit.h）—— 大字号块优先。
  ② **行尾词**：作者行以「著 / 主编 / 译 …」收尾；出版社行含「出版社 / PRESS」；
    这些行即使字号不小也能确定地排除。

【策略：宁滥毋缺】评估口径是「真值书名是输出文本的**子串**」——
多保留一块可疑文本无害（子串照样命中），漏掉书名的任何一段则直接 miss。
所以只做「确定性地剔除」，不做「激进地挑选」。
"""
import re

# 作者行：以「著述动词」收尾的短行（长行可能是书名里带"著"字，须限制长度）
AUTHOR_TAIL = re.compile(
    r"(著|主编|编著|编者|选编|编|译|等译|合译|翻译|绘|绘图|摄影|校注|点校|整理|"
    r"口述|执笔|撰|编写|改编|监制|策划)(?:者)?$")

# 出版社行
PUB = re.compile(r"(出版社|出版有限公司|出版集团|出版总社|PRESS|Press|press|出版\b)")

# 系列名常见词（只降权，不剔除——系列名旁边常紧贴书名，剔除会破坏拼接）
SERIES = re.compile(r"(读本|丛书|系列|书系|文库|全集|选集|典藏|经典)")

# 版次 / 册次 / 定价等杂项行
MISC = re.compile(r"^(\(第?\s*\d+\s*(版|次|册|卷|辑)?\)|第?\s*\d+\s*(版|次|印)|"
                  r"上下册|全\d卷|精装|平装|典藏版|纪念版|修订版|新版|\d+元)")


def _is_author(text: str) -> bool:
    t = text.strip()
    return bool(t) and len(t) <= 14 and bool(AUTHOR_TAIL.search(t))


def _is_pub(text: str) -> bool:
    return bool(PUB.search(text))


def _is_misc(text: str) -> bool:
    t = text.strip()
    return bool(t) and len(t) <= 12 and bool(MISC.match(t))


def extract_title(title_raw):
    """从一条记录的 title_raw（书脊带挂上来的文本块）里拼出书名候选文本。

    title_raw: [(x, score, text, h), ...]   （h = 字号，缺省 0）
    返回：拼接后的书名候选文本（子串口径，宁多勿漏）。
    """
    if not title_raw:
        return ""
    blocks = []
    for item in title_raw:
        x, score, text = item[0], item[1], item[2]
        h = item[3] if len(item) > 3 else 0.0
        t = (text or "").strip()
        if not t:
            continue
        if _is_pub(t) or _is_misc(t):
            continue
        blocks.append((x, score, t, h))

    if not blocks:
        return ""

    # 字号参考值：本条记录里出现过的最大字号。
    # 若无字号信息（旧缓存），退化为「全部保留」。
    hs = [b[3] for b in blocks if b[3] > 0]
    ref_h = max(hs) if hs else 0.0

    keep = []
    for x, score, t, h in blocks:
        if _is_author(t) and (not ref_h or h < ref_h * 1.0):
            # 作者行；若字号达到最大字号（书名本身以"著"结尾的罕见），仍剔除
            continue
        if ref_h and h and h < ref_h * 0.45:
            # 明显小字（定价、社名行）—— 但剔除要保守，阈值收得很低
            continue
        keep.append((x, t))

    if not keep:            # 全被过滤掉时退回全拼接（宁滥毋缺）
        keep = [(b[0], b[2]) for b in blocks]

    keep.sort(key=lambda z: z[0])
    return "".join(t for _, t in keep)
