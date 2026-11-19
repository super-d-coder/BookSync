# -*- coding: utf-8 -*-
"""数据库连接与建表。

库文件默认在 `booksync/data/booksync.db`（这个目录不入 git）。

三个 PRAGMA 各自的作用：
  · WAL          —— 读不阻塞写、写不阻塞读。SQLite 做"单机队列"的前提
  · busy_timeout —— 两个进程同时写时，等 5 秒再报错，而不是立刻失败
  · foreign_keys —— 每条连接都要单独开，不是库的属性

为什么连接要跨线程 + 加锁
------------------------
FastAPI 的同步端点在线程池里跑，每个请求可能落在不同线程。sqlite3 的连接对象
不允许跨线程使用（`check_same_thread`），而"每个请求新建连接"又把 WAL 的优势
抵消掉。所以这里用 `check_same_thread=False` 放行，再用一把递归锁把所有 SQL
串行化 —— 单机、内网、十几个人的规模，串行完全够，而且彻底避免
"database is locked" 和 "SQLite objects created in a thread..."。
"""
import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[2]   # booksync/core
PKG_DIR = CORE_DIR.parent                       # booksync
PROJECT_ROOT = PKG_DIR.parent                   # 项目根

# 运行数据统一放在项目根的 data/runtime/ —— 与 data/reference（馆方凭证，
# 必须入库）分开。这样 .gitignore 只需一句话，不会漏掉某个新产物。
DB_PATH = PROJECT_ROOT / "data" / "runtime" / "booksync.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


class LockedConnection(sqlite3.Connection):
    """给 execute / executemany / commit 上锁的 sqlite3 连接。

    子类化而不是包装，是为了让仓库层继续写 `conn.execute(...)` ——
    不用为了线程安全改几十处调用点。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = threading.RLock()

    def execute(self, *args, **kwargs):
        with self._lock:
            return super().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        with self._lock:
            return super().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        with self._lock:
            return super().executescript(*args, **kwargs)

    def commit(self):
        with self._lock:
            return super().commit()

    def rollback(self):
        with self._lock:
            return super().rollback()

    @contextmanager
    def transaction(self):
        """把一组语句连同 commit 包成**一次**加锁的原子操作。

        为什么单条 execute 加锁不够：sqlite3 的隐式事务是"每条连接一个"，
        两条语句之间只要别的线程调了一次 commit，就会把上一条一起提交掉。
        `finish()` 的"降级旧结果 + 落读数 + 标记 done"一旦被撕开，
        轻则格子暂时没有当前结果，重则那条 scan 卡在 running 永远不 done。
        """
        with self._lock:
            try:
                yield self
            except Exception:
                super().rollback()
                raise
            else:
                super().commit()


def connect(db_path=None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=5.0, check_same_thread=False,
                           factory=LockedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    # ★ 顺序不能反：先把老表迁到当前形状，再跑 schema.sql。
    # schema.sql 末尾有 `CREATE INDEX ... ON actions(cell_id)`，老库的 actions
    # 还没有 cell_id —— 先跑 schema 会直接 `no such column: cell_id`，服务起不来。
    # 迁移自己是幂等的：新库没有表，两个 migrate 都会立刻返回。
    _migrate_actions(conn)
    _migrate_observations_outline(conn)
    _migrate_observations_volume(conn)
    _migrate_observations_fragments(conn)
    _migrate_observations_source(conn)
    _migrate_scans_manual_cell(conn)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()


def _migrate_scans_manual_cell(conn: sqlite3.Connection) -> None:
    """加 `scans.manual_cell_id`：**人标的那个格号，永不覆盖**。

    为什么要有它（2026-11-05）：格号不再由人说了算 —— 识别完按读数重新算。
    但"人当时标的是哪一格"是事实，必须留痕：否则事后分不清
    "机器认错了" 还是 "人本来就点错了"，也没法统计系统自动改了多少。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(scans)")}
    if not cols or "manual_cell_id" in cols:
        return
    conn.execute("ALTER TABLE scans ADD COLUMN manual_cell_id INTEGER REFERENCES cells(cell_id)")
    # 老数据：当时绑的就是人标的，回填
    conn.execute("UPDATE scans SET manual_cell_id = cell_id WHERE manual_cell_id IS NULL")
    conn.commit()


_ACTIONS_DDL = """
CREATE TABLE actions_new (
  action_id         INTEGER PRIMARY KEY,
  scan_id           INTEGER REFERENCES scans(scan_id),
  cell_id           INTEGER REFERENCES cells(cell_id),
  round_id          INTEGER REFERENCES rounds(round_id),
  obs_id            INTEGER REFERENCES observations(obs_id),
  type              TEXT NOT NULL CHECK (type IN
                    ('confirm','correct','wrong_shelf','unreadable','reshelved',
                     'empty','deleted','revoke')),
  corrected_call_no TEXT,
  operator          TEXT,
  at                TEXT NOT NULL,
  note              TEXT,
  revokes           INTEGER REFERENCES actions(action_id),
  CHECK (scan_id IS NOT NULL
         OR (cell_id IS NOT NULL AND round_id IS NOT NULL
             AND obs_id IS NULL AND type IN ('empty','revoke')))
);
"""
"""必须和 `schema.sql` 的 actions 块逐字对应 —— 一份建新库、一份重建老库。
两份不一致的后果是"新机器能跑、从老库升上来的跑不了"（这个坑今天踩过）。"""


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def _migrate_actions(conn: sqlite3.Connection) -> None:
    """把老库的 `actions` 表升级到现在的形状。

    走过四版：
      v1（10-30 上午）：CHECK 里加 `empty`（整格确实是空的）
      v2（10-30 晚）  ：`scan_id` 改可空 + 加 `cell_id`
      v3（10-30 晚二）：加 `round_id` —— 没拍的格子也能置空之后，
                        那条结论必须知道属于哪一轮，否则下一轮会串味
                        （上一轮标的空架，这一轮照样显示已处理）
      v4（11-16）      ：CHECK 里加 `deleted`（这条读数不成立，但记录保留）

    SQLite 改不了 CHECK、也改不了 NOT NULL，只能整表重建：
    建新表 → 拷数据 → 删旧表 → 改名 → 补索引。全程一个事务，失败回滚，
    前后校验行数。幂等：`round_id` 列齐全**且** CHECK 里有 `deleted` 就返回。
    v2 的库（有 cell_id 没 round_id）也必须重建，所以两个判据都要看。
    """
    if not _has_column(conn, "actions", "scan_id"):
        return                                    # 表还不存在（新库由 schema.sql 建）
    has_round = _has_column(conn, "actions", "round_id")
    ddl_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='actions'").fetchone()
    has_deleted = bool(ddl_row and ddl_row[0] and "deleted" in ddl_row[0])
    if has_round and has_deleted:
        return                                    # 已是 v3

    before = int(conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0])
    has_cell = _has_column(conn, "actions", "cell_id")
    if has_cell and not has_round:
        # v2 允许"没拍就置空"但没存 round_id。这种行没法自动补轮次 ——
        # 猜一个轮次比报错更糟（会把结论挂到错的轮上），所以直接说清楚。
        # 实际上 v2 的接口没开通过（没有 /cells/{code}/empty），这里只是兜底。
        bad = int(conn.execute(
            "SELECT COUNT(*) FROM actions WHERE scan_id IS NULL").fetchone()[0])
        if bad:
            raise RuntimeError(
                f"actions 里有 {bad} 条没有 scan_id 的旧结论，缺 round_id，无法自动迁移。"
                "请先手工补上 round_id（或删掉这几条开发期数据）再启动。")
    # PRAGMA 必须在事务外改，否则是空操作
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.executescript(
            "BEGIN;\n"
            + _ACTIONS_DDL
            + "INSERT INTO actions_new(action_id, scan_id, cell_id, round_id, obs_id,"
              " type, corrected_call_no, operator, at, note, revokes)"
              " SELECT action_id, scan_id, "
            + ("cell_id" if has_cell else "NULL")
            + ", "
            # v3→v4 重建时必须把 round_id 抄过去，写成 NULL 会把"哪一轮的空架结论"
            # 全部抹掉（下一轮就会串味）
            + ("round_id" if has_round else "NULL")
            + ", obs_id, type, corrected_call_no, operator, at, note, revokes"
              " FROM actions;\n"
            "DROP TABLE actions;\n"
            "ALTER TABLE actions_new RENAME TO actions;\n"
            # 索引随旧表一起没了，必须补回来（读处置的查询全靠它们）
            "CREATE INDEX IF NOT EXISTS idx_actions_obs  ON actions(obs_id, action_id);\n"
            "CREATE INDEX IF NOT EXISTS idx_actions_scan ON actions(scan_id, action_id);\n"
            "CREATE INDEX IF NOT EXISTS idx_actions_cell ON actions(cell_id, action_id);\n"
            "COMMIT;\n")
    finally:
        conn.execute("PRAGMA foreign_keys=ON")

    after = int(conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0])
    if after != before:
        raise RuntimeError(
            f"actions 表重建后行数对不上（{before} → {after}），请从备份恢复后再启动")
    logging.getLogger("booksync").info(
        "actions 迁移完成：CHECK 含 deleted（%d 条历史处置保留）", after)


def _migrate_observations_outline(conn: sqlite3.Connection) -> None:
    """给老库的 `observations` 补 `outline` 列（每本书的四边形，JSON）。

    加列用 ALTER TABLE 就够，不用重建：新列默认 NULL，
    老数据（`real` 引擎读出来的）本来就没有四边形，前端按空处理。
    """
    if not _has_column(conn, "observations", "scan_id"):
        return                                    # 表不存在
    if _has_column(conn, "observations", "outline"):
        return
    conn.execute("ALTER TABLE observations ADD COLUMN outline TEXT")
    conn.commit()
    logging.getLogger("booksync").info("observations 迁移完成：已补 outline 列")


def _migrate_observations_source(conn: sqlite3.Connection) -> None:
    """给老库的 `observations` 补 `source` 列（`ocr` / `manual`）。

    老数据全是引擎读出来的，默认值就是 `ocr` —— 不用回填。
    这一列同时是"删除时的白名单"（`manual` / `ocr` 都放行，不认识的来源拒绝）；
    删除本身是软删，见 `_migrate_actions` 的 v4 说明。
    """
    if not _has_column(conn, "observations", "scan_id"):
        return
    if _has_column(conn, "observations", "source"):
        return
    conn.execute("ALTER TABLE observations ADD COLUMN source TEXT NOT NULL DEFAULT 'ocr'")
    conn.commit()
    logging.getLogger("booksync").info("observations 迁移完成：已补 source 列")


def _migrate_observations_volume(conn: sqlite3.Connection) -> None:
    """给老库的 `observations` 补 `volume_raw` 列（卷次原文，如 `(27)`）。

    加列用 ALTER TABLE 就够：新列默认 NULL。老数据本来就没记卷次
    （引擎 2026-10-30 才学会读它），前端按"这本书没有卷次"处理 ——
    这不是缺数据，是那时根本没读。
    """
    if not _has_column(conn, "observations", "scan_id"):
        return                                    # 表不存在（新库由 schema.sql 建）
    if _has_column(conn, "observations", "volume_raw"):
        return
    conn.execute("ALTER TABLE observations ADD COLUMN volume_raw TEXT")
    conn.commit()
    logging.getLogger("booksync").info("observations 迁移完成：已补 volume_raw 列")


def _migrate_observations_fragments(conn: sqlite3.Connection) -> None:
    """给老库的 `observations` 补 `fragments` 列（这本书读到的全部文字，JSON）。

    老数据是 NULL —— 那时引擎读到了也没落库，**不是缺数据**，是那会儿没记。
    前端必须把 NULL 当成"没有原文可看"，降级成原来的样子（只显示 cls/cutter）。
    """
    if not _has_column(conn, "observations", "scan_id"):
        return                                    # 表不存在（新库由 schema.sql 建）
    if _has_column(conn, "observations", "fragments"):
        return
    conn.execute("ALTER TABLE observations ADD COLUMN fragments TEXT")
    conn.commit()
    logging.getLogger("booksync").info("observations 迁移完成：已补 fragments 列")
