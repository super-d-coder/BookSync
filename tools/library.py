# -*- coding: utf-8 -*-
"""按格号生成 / 修复「标准图库」—— 一格一张，交接给别人直接用。

日常**不需要跑这个脚本**：服务和识别跑着的时候会自动同步
（识别完成、人工改格各触发一次，见 `ReadingServiceImpl` + `PATCH /scans/{id}/cell`）。
这个脚本只管三件事：

  1. **从 0 建**（新机器、第一次交接）；
  2. **修**（有人手删/手拷乱了，或者以前没开图库）；
  3. **对账**（图库里多出来的旧文件——格号改了、轮次清了——一次清掉）。

选图规则（和运行时完全一致，不一样就是 bug）：
    每格取 `scans.status='done'` 且 `(round_id, scan_id)` 最大的那一张。
    superseded / rejected / failed 一律不进 —— 它们不是"这一格的标准样子"。

默认 **dry-run**：只打印要写哪个文件、要删哪个，一个字节不动。
真写必须显式 `--yes`。

用法：
    python tools/library.py                      # 看看会生成什么（不动）
    python tools/library.py --yes                # 真写（默认 link，同盘硬链接）
    python tools/library.py --yes --copy         # 真拷贝（要拷给别人带走时用）
    python tools/library.py --yes --out D:\\图库   # 写到别的目录
    python tools/library.py --yes --prune        # 顺手删掉图库里多余的文件

注意：
    · **服务可以不重启**：脚本直接读库，写完以后运行中的同步会接着覆盖，不冲突。
    · `--prune` 会删文件，删之前一定先不带 `--yes` 看一眼清单。
    · link 模式跨盘会自动退回复制，不会报错。
"""
import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.app.settings import DB_PATH, LIBRARY_DIR, LIBRARY_MODE  # noqa: E402
from booksync.core.infrastructure.storage.library import CellPhotoLibrary  # noqa: E402
from booksync.core.infrastructure.storage.repo import LocalFileStorage      # noqa: E402

SQL_LATEST_DONE = """
SELECT k.stack_no || sd.code AS side, c.code AS cell_code,
       s.scan_id, s.round_id, s.image_path
  FROM cells c
  JOIN sides sd ON sd.side_id = c.side_id
  JOIN stacks k  ON k.stack_id = sd.stack_id
  JOIN scans s   ON s.cell_id = c.cell_id AND s.status = 'done'
 WHERE s.scan_id = (
        SELECT s2.scan_id FROM scans s2
         WHERE s2.cell_id = c.cell_id AND s2.status = 'done'
         ORDER BY s2.round_id DESC, s2.scan_id DESC LIMIT 1)
 ORDER BY k.stack_no, sd.code, c.col_no, c.row_no
"""
"""**按数值排，不按字符串**：架号有 `1A` 也有 `10A`，列有 `2` 也有 `10` ——
字符串序会把 `10A` 排到 `1A` 前面、`-10-` 排到 `-2-` 前面，清单看着就乱。
（磁盘上的文件顺序不影响浏览：资源管理器自己按名字排，而且是自然排序。）"""


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def main() -> int:
    ap = argparse.ArgumentParser(description="按格号生成/修复标准图库（一格一张）")
    ap.add_argument("--out", default=str(LIBRARY_DIR), help=f"输出目录（默认 {LIBRARY_DIR}）")
    ap.add_argument("--copy", action="store_true",
                    help="真拷贝（默认硬链接；跨盘会自动退回复制）")
    ap.add_argument("--prune", action="store_true", help="删掉图库里多余的文件（对账）")
    ap.add_argument("--yes", action="store_true", help="真的写（默认只打印清单）")
    args = ap.parse_args()

    db = Path(DB_PATH)
    if not db.exists():
        print(f"库里没有数据库：{db}")
        return 2
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(SQL_LATEST_DONE).fetchall()

    out = Path(args.out)
    files = LocalFileStorage(ROOT / "data" / "runtime" / "scans")
    # 图库自己要用的存储端口：只借 abspath（把相对路径解析成真实路径）
    lib = CellPhotoLibrary(out, files, mode="copy" if args.copy else LIBRARY_MODE)

    expect = {r["cell_code"] for r in rows}
    print(f"选中 {len(rows)} 格（有 done 的格子）；输出 → {out}")
    print(f"模式：{'copy' if args.copy else LIBRARY_MODE}"
          f"{'' if args.yes else '  ·  dry-run，不动文件'}")

    written = same = 0
    total = 0
    for r in rows:
        dst = lib.path_of(r["cell_code"])
        src = Path(files.abspath(r["image_path"]))
        size = src.stat().st_size if src.exists() else 0
        total += size
        if not args.yes:
            mark = "有" if dst.exists() else "新"
            print(f"  [{mark}] {r['cell_code']:<10} ← {r['image_path']}")
            written += 1
            continue
        try:
            action = lib.put(r["cell_code"], r["image_path"])
        except Exception as e:                     # noqa: BLE001
            print(f"  ✗ {r['cell_code']}: {e}")
            continue
        if action == "same":
            same += 1
        else:
            written += 1

    if args.yes:
        print(f"写入 {written} 个（其中内容相同的跳过 {same} 个），约 {human(total)}")

    # 对账：图库里多出来的（格号已经不该有图 / 改过格）
    if args.prune and out.exists():
        extra = [p for p in out.rglob("*.jpg")
                 if p.stem not in expect]
        print(f"图库里多余的文件：{len(extra)} 个")
        for p in extra[:50]:
            print(f"  [删] {p.relative_to(out)}")
        if len(extra) > 50:
            print(f"  …… 还有 {len(extra) - 50} 个")
        if args.yes:
            for p in extra:
                try:
                    p.unlink()
                except OSError as e:
                    print(f"  ✗ {p}: {e}")
            print(f"已删 {len(extra)} 个")
        elif extra:
            print("（加 --yes 才会真删）")

    if not args.yes:
        print("\n这是 dry-run。确认清单没问题再加 --yes 真写。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
