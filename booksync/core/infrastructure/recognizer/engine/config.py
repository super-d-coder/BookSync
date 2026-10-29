# -*- coding: utf-8 -*-
"""engine 全局参数。

所有可调项集中在这里：改参数不改逻辑，跑出来的数字就能对上是谁改的。
当前数值针对 data/book/1.jpg（34B-5-2 格）标定。
"""
from pathlib import Path

def _project_root() -> Path:
    """向上找项目根（同时有 main.py 和 booksync/ 的那一层）。

    不用 parents[N] 数层数 —— 文件一挪层数就变，那种写法迟早悄悄指错地方。
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "main.py").exists() and (parent / "booksync").is_dir():
            return parent
    return here.parents[5]


ROOT = _project_root()
DATA_DIR = ROOT / "data" / "book"
OUT_DIR = ROOT / "data" / "runtime" / "cache"
TRUTH_FILE = ROOT / "data" / "truth" / "34B-5-2.export.json"

# ── 条带定位（原图像素 y 范围）─────────────────────────────────
# 「书标带」= 贴在书脊下部的那排白标签，索书号印在上面；
# 「书脊带」  = 书名 / 作者 / 系列名所在区域。
# 这两个数值是针对 1.jpg 手工标定的，换图需重新标定（自动定位见 scan.locate_bands 的 TODO）。
BAND_LABEL = (1980, 2420)   # 高约 440 px
BAND_SPINE = (180, 1950)    # 高约 1770 px

# ── OCR 模型 ─────────────────────────────────────────────────
# "medium" = PP-OCRv6_medium（默认，最准但最慢）
# "mobile" = PP-OCRv5_mobile（实测同一张图推理 20.49s -> 4.87s，快 4.2 倍，
#            检出块数相同；精度需在真值格上对比后决定是否作为默认）
OCR_MODEL = "medium"

# ── 扫描参数 ─────────────────────────────────────────────────
# 2026-09-27 起：GPU（paddle-gpu venv）为默认运行方式。
# NSEG 4->2：旧结论「降段掉精度」是在 CPU + DET_LIMIT 2000 的缩水体制下测的；
# GPU 上 DET_LIMIT=4000 时 NSEG=2 不触发任何内部缩放，实测精度持平、更快。
NSEG = 2          # 水平分段数：控制旋转后图的长边，避免被 OCR 内部缩放掉字高
OVERLAP = 180     # 段间重叠像素，防止某本书正好落在分段缝上被切断
DET_LIMIT = 4000  # OCR 检测阶段长边上限；>= 旋转后长边时不做任何缩放
                  # （GPU 实测 4000 无压力；CPU 环境建议改回 2000）
LABEL_ZOOM = 2.0  # 书标上的字偏小，先放大再送
SPINE_ZOOM = 1.0

# ── 归因：把文本块归到「哪一本书」────────────────────────────
CLUSTER_GAP = 70  # 仅在书脊带做粗分组时使用；密集区不可靠，见 build.py 顶部说明
# 重叠段造成的重复命中，坐标反推是精确的，实测 x 差 <= 2 px；
# 而同一本书内部相邻文本块的 x 差可达 4~5 px。故容差必须取很小，
# 否则会把书内不同块当成重复而丢掉（曾用 25，丢掉大量真实 token）。
DEDUP_X = 4
ATTACH_MAX = 70   # 书脊文字挂到索书号记录上的最大 x 距离（弱关联）

# ── 多路投票（2026-09-27 新增）──────────────────────────────
# 每段跑两遍：原图 + CLAHE 对比度增强（学长方案里有、此前漏掉的一环）。
# 浅色字印在浅色底上时（实测《腰鼓》原图读成「腰故」），两路错误不重叠，
# 文本块级投票能把对的挑出来。
VOTES = ["orig", "clahe"]
VOTE_X = 3.0      # 跨变体视为「同一物理文本行」的 x 容差；
                  # 必须 < 书内相邻块间距（4~5 px），否则会把书内不同块误并
CLAHE_CLIP = 2.0  # CLAHE 截断强度（与学长 book_ocr.py 一致）
CLAHE_TILE = 8    # CLAHE 网格
