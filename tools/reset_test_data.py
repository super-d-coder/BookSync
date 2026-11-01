# -*- coding: utf-8 -*-
"""一键清除**测试流水**：拍摄记录、读数、人工处置、引擎缓存、临时文件。

保留什么（这是本脚本最重要的部分，别改）：
    · 位置组 `floors / stacks / sides / cells`（6417 格）—— 它是**配置**不是测试数据。
      清掉以后服务启动会自己重新导（`container.build` → `ensure_seeded`），
      但没必要每次清都重建一遍；
    · `rounds`（轮次）—— 清点活动的容器，删了前端就没有"当前轮次"；
    · `data/book`、`data/truth`、`data/reference` —— 测试图、真值、馆方凭证，一个都不碰；
    · `scans/` 里的原图**默认不删** —— 那是原始证据，删了不可逆；重传是同名覆盖，
      不影响重测。真要连图一起清，加 `--images`。

默认 dry-run，只报数不动手。真删必须显式 `--yes`，执行前自动备份库。

用法：
    python tools/reset_test_data.py                  # 看看会删什么（不动）
    python tools/reset_test_data.py --yes            # 备份 + 清库 + 清缓存/临时
    python tools/reset_test_data.py --yes --images   # 连上传的原图一起删
    python tools/reset_test_data.py --yes --no-backup

注意：
    · **先停服务再清**。服务在跑时库被 WAL 锁着，而且它内存里还是旧状态，
      清完不重启会看到"清了个寂寞"。脚本碰到锁会直接告诉你。
    · 备份在 `data/runtime/booksync.db.bak-<时间戳>`，确认不要了再自己删
      （脚本不自动删备份，删备份这种事不该由工具替人决定）。
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from booksync.core.app.settings import DATA_DIR, DB_PATH   # noqa: E402

TEST_TABLES = ("actions", "observations", "scans")
"""按外键顺序排：actions 引用 observations/scans，observations 引用 scans。"""
KEEP_TABLES = ("cells", "sides", "stacks", "floors", "rounds")


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def dir_stats(d: Path) -> tuple[int, int]:
    if not d.exists():
        return 0, 0
    files = [p for p in d.rglob("*") if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def counts(conn: sqlite3.Connection) -> dict:
    out = {}
    for t in TEST_TABLES + KEEP_TABLES:
        try:
            out[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
        except sqlite3.OperationalError:
            out[t] = -1                    # 表不存在（半初始化），照常显示
    return out


def clear_dir(d: Path) -> int:
    """删目录下的文件（保留目录本身，引擎启动时不用再建）。"""
    if not d.exists():
        d.mkdir(parents=True, exist_ok=True)
        return 0
    files = [p for p in d.rglob("*") if p.is_file()]
    for p in files:
        p.unlink()
    for sub in sorted((p for p in d.rglob("*") if p.is_dir()), reverse=True):
        try:
            sub.rmdir()
        except OSError:
            pass                           # 非空（同时有别的进程在写）就留着，不硬删
    return len(files)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="清除 BookSync 的测试流水（保留位置组与轮次）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="不加 --yes 只看不删。")
    ap.add_argument("--yes", action="store_true", help="真的执行（不加则 dry-run）")
    ap.add_argument("--images", action="store_true",
                    help="连 data/runtime/scans/ 里上传的原图一起删（不可逆）")
    ap.add_argument("--no-backup", action="store_true", help="跳过备份（不建议）")
    a = ap.parse_args()

    if not DB_PATH.exists():
        print(f"数据库不存在：{DB_PATH}")
        return 1

    # 安全闸：只允许动 data/runtime 下的库。防止 BOOKSYNC_DB 指向别处时误删生产数据。
    try:
        DB_PATH.resolve().relative_to(DATA_DIR.resolve())
    except ValueError:
        print(f"拒绝执行：库不在 data/runtime 下（{DB_PATH}）")
        return 1

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    before = counts(conn)

    print(f"库：{DB_PATH}")
    for t in TEST_TABLES:
        print(f"  将清空  {t:<13}{before[t]:>6} 行")
    for t in KEEP_TABLES:
        print(f"  保留    {t:<13}{before[t]:>6}")
    for name in ("cache", "tmp"):
        n, size = dir_stats(DATA_DIR / name)
        print(f"  将清空  {name + '/':<13}{n:>6} 个文件（{human(size)}）")
    n, size = dir_stats(DATA_DIR / "scans")
    print(f"  {'将清空  ' if a.images else '保留    '}{'scans/':<13}{n:>6} 张原图（{human(size)}）"
          + ("" if a.images else "   ← 要连图一起删，加 --images"))

    if not a.yes:
        print("\n以上是 dry-run，什么都没动。确认要清再加 --yes：")
        print(f"  python tools/reset_test_data.py --yes{' --images' if a.images else ''}")
        conn.close()
        return 0

    if not a.no_backup:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = DB_PATH.with_name(f"{DB_PATH.name}.bak-{stamp}")
        dst = sqlite3.connect(bak)
        conn.backup(dst)                   # 一致性快照（WAL 里没落盘的也带上）
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst.execute("PRAGMA journal_mode=DELETE")   # 备份只读用，别留 -wal/-shm 尾巴
        dst.close()
        print(f"\n已备份：{bak.name}（{human(bak.stat().st_size)}）")

    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:                          # 一个事务，全成功或全不动
            for t in TEST_TABLES:
                conn.execute(f"DELETE FROM {t}")
    except sqlite3.OperationalError as e:
        print(f"\n清库失败：{e}")
        print("服务大概还在跑（库被锁）。先停掉 python main.py 再执行。")
        conn.close()
        return 1
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("VACUUM")
    after = counts(conn)
    conn.close()
    print("已清空：" + "、".join(f"{t} {before[t]}→{after[t]}" for t in TEST_TABLES))

    for name in ("cache", "tmp"):
        print(f"已清空 {name}/：{clear_dir(DATA_DIR / name)} 个文件")
    if a.images:
        print(f"已清空 scans/：{clear_dir(DATA_DIR / 'scans')} 张原图")

    print(f"\n清了。位置组没动（cells {after['cells']} 格、rounds {after['rounds']} 个轮次）。")
    print("服务没在跑的话，`python main.py` 起来就能接着拍。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
