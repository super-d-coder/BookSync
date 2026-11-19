# -*- coding: utf-8 -*-
"""路径与可调参数。**只放路径和"用哪个实现"，不放业务规则。**

业务阈值（码宽下限等）住在 `domain/.../model/valobj.py` 的 SubmitPolicy 里，
这里只决定"要不要覆盖默认值"。这样 domain 永远不需要反过来 import app。
"""
import os
from pathlib import Path

from ..infrastructure.db.connection import DB_PATH as _DEFAULT_DB_PATH

PKG_DIR = Path(__file__).resolve().parents[2]      # booksync/
PROJECT_ROOT = PKG_DIR.parent                      # 项目根
DATA_DIR = Path(os.environ.get("BOOKSYNC_DATA", PROJECT_ROOT / "data" / "runtime"))

# 默认值来自 infrastructure/db/connection.py（那里是唯一真值源），
# 这里只负责"允许环境变量覆盖"。两处各写一个常量是上一版的问题，已合并。
DB_PATH = Path(os.environ.get("BOOKSYNC_DB", _DEFAULT_DB_PATH))
SCANS_DIR = DATA_DIR / "scans"        # 原图，按内容哈希分桶
CACHE_DIR = DATA_DIR / "cache"        # 引擎中间产物，可再生
TMP_DIR = DATA_DIR / "tmp"            # 引擎要文件路径，用完即弃

WEB_DIR = PKG_DIR / "web"             # 前端静态文件（无构建，改完刷新即生效）

CATALOG_XLSX = Path(os.environ.get(
    "BOOKSYNC_CATALOG",
    PROJECT_ROOT / "data" / "reference" / "4层I类在馆33547册.xlsx"))
"""对账的分母。现在是 I 类（20~33 架）；拿到 J 类后改这一个环境变量即可换源。

没有这份文件时系统照样跑，只是所有面显示"无馆方数据" —— 只能记录，不能判对错。"""

TITLE_XLSX = Path(os.environ.get(
    "BOOKSYNC_TITLE_XLSX",
    PROJECT_ROOT / "data" / "reference" / "4层I类馆藏33781册.xlsx"))
"""题名反查用的清单。**故意和对账用的那份不同**：

    对账要的是"这一面应该有哪些书" → 必须用「在馆」33547 册（借出的不该算缺）；
    反查要的是"这个索书号叫什么名字" → 用「馆藏」33781 册（含借出，覆盖更全）。

两份表相差 234 册（=借出数），对账口径不能混。"""

# ── 每格一张的「标准图库」（交接用，2026-11-16 加）──────────────
# `<面>/<格号>.jpg`，一格一张、同名覆盖。纯派生目录：能整包拷给别人直接用，
# 删了也能靠 `tools/library.py --build` 从库里重建。
_lib_env = (os.environ.get("BOOKSYNC_LIBRARY") or "").strip()
LIBRARY_ON = _lib_env.lower() not in ("0", "off", "false", "none")
LIBRARY_DIR = Path(_lib_env) if (_lib_env and LIBRARY_ON) else DATA_DIR / "library"
"""图库位置。默认在数据目录下（跟 `scans/` 同盘 → 能用硬链接，零额外空间）。
想放到别的盘就设 `BOOKSYNC_LIBRARY=D:\\BookSync图库`（那次会自动退回复制）。
`BOOKSYNC_LIBRARY=0` 关掉整套图库同步。"""

LIBRARY_MODE = (os.environ.get("BOOKSYNC_LIBRARY_MODE") or "link").strip().lower()
"""`link`（默认，同盘硬链接，不占额外空间）或 `copy`（真拷贝，可单独设只读）。
硬链接跨盘会自动退回复制，所以换盘不用改这个值。"""

CELL_RANGES_XLSX = Path(os.environ.get(
    "BOOKSYNC_CELL_RANGES",
    PROJECT_ROOT / "data" / "reference" / "3.4阅览室图书每列索书号--条形号.xlsx"))
"""格级「首本索书号 → 尾本索书号」表。**拿读数反推格号用**（2026-11-05 加）。

I 类书架全部没贴一维码，格号不能靠条码；这张表让"读完一格的书"能反查它在哪一格。
没有这份文件时系统照样拍、照样读，只是认格要手输 —— 不报错、不阻塞。"""

ENGINE = os.environ.get("BOOKSYNC_ENGINE", "spine")
"""识别引擎。两个实现都实现了同一个 `IRecognizerPort`，业务层不需要知道换过：

    spine = `recognizer/spine/`：YOLO 分割每一本 -> 按 mask 立正 -> 逐本 OCR。
            **2026-10-30 起是默认**（主人拍板："以后所有都基于新引擎"）。
            基础依赖 onnxruntime + paddleocr + opencv（不含 torch）。
            额外好处：每本书有 `outline`，复核页能把那一本框出来。
    real  = `recognizer/engine/`（原 reader2）：整带直读，不切书。
            成熟度高（2 路投票 + 第三路裁窗仲裁 + 三处纠错），保留用于对比和回退。

回退只要 `BOOKSYNC_ENGINE=real`，不用动任何业务代码。
"""

SPINE_MODEL = Path(os.environ.get(
    "BOOKSYNC_SPINE_ONNX", PROJECT_ROOT / "weights" / "spine_seg.onnx"))
"""分割模型。导出方式见 `recognizer/spine/seg.py` 的文件头。"""

MIN_BARCODE_PX = float(os.environ.get("BOOKSYNC_MIN_BARCODE_PX", 200))
"""**只用于日志**，不再拒收（2026-11-16）。低于它会打一条 warning 留数据，
但图照收、照识别 —— 码宽测不出字清不清楚（见 `SubmitPolicy.min_barcode_px`）。
它覆盖的是 `SubmitPolicy` 的默认值，而那个默认值现在也只剩日志用途。"""
