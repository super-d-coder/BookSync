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
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()
