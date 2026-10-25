# -*- coding: utf-8 -*-
"""SQLite 连接与表结构。DDL 按《前后端接口文档 v2》§6，外加两处：

1. `items.barcode`（任务书 §二·1：书的物理身份，识别后由服务层反查 catalog 回填）
2. `cell_ranges_anomaly`（任务书 §任务A：馆方表中「起点>终点 / 与相邻格不衔接」的
   可疑格台账 —— 原样导入馆方数据，不修改，只标记；判定时这些格一律 suspect）

`cell_source` 的 CHECK 含 `inferred`（任务书 §二·2：v1 只预留枚举值，不实现推断）。
"""
import sqlite3
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
DB_PATH = SERVER_DIR / "data" / "app.db"
STORAGE_DIR = SERVER_DIR / "storage"

SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds(
  round_id TEXT PRIMARY KEY, name TEXT,
  status TEXT CHECK(status IN ('open','closed')) DEFAULT 'open',
  started_at TEXT, closed_at TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS cells(
  cell_id TEXT PRIMARY KEY,
  side    TEXT,
  active  INTEGER DEFAULT 1);

CREATE TABLE IF NOT EXISTS captures(
  capture_id  TEXT PRIMARY KEY,
  round_id    TEXT REFERENCES rounds,
  cell_id     TEXT,
  cell_source TEXT CHECK(cell_source IN ('barcode','manual','none','inferred')),
  status      TEXT CHECK(status IN ('ok','partial','rejected','failed')),
  reject_reason TEXT, degrade_reasons TEXT,
  image_path  TEXT, thumb_path TEXT, overlay_path TEXT,
  norm_scale  REAL, barcode_px INTEGER,
  est_books   INTEGER, est_missing INTEGER,
  result_json TEXT,
  engine_ver  TEXT, elapsed_ms INTEGER,
  operator    TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS items(
  item_id     INTEGER PRIMARY KEY,
  capture_id  TEXT REFERENCES captures,
  cell_id     TEXT,
  x REAL, seq INTEGER,
  call_no TEXT, cls TEXT, cutter TEXT, complete INTEGER,
  cls_score REAL, cutter_score REAL,
  title_text TEXT, flags TEXT,
  barcode TEXT,
  corrected_title TEXT,        -- 人工改索书号后，从书目库回填的正确书名
  verdict TEXT CHECK(verdict IN ('ok','misplaced','suspect')),
  reason  TEXT,
  target_side TEXT, target_cell TEXT,
  evidence_path TEXT);

CREATE TABLE IF NOT EXISTS actions(
  id INTEGER PRIMARY KEY,
  item_id INTEGER REFERENCES items,
  type   TEXT CHECK(type IN ('review','reshelve','revoke')),
  result TEXT,
  revokes INTEGER REFERENCES actions(id),
  corrected_call_no TEXT,
  operator TEXT, at TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS catalog(
  barcode TEXT PRIMARY KEY, title TEXT, author TEXT, call_no TEXT,
  shelf_side TEXT, shelf_cell TEXT, location TEXT, status TEXT);
CREATE INDEX IF NOT EXISTS idx_catalog_title  ON catalog(title);
CREATE INDEX IF NOT EXISTS idx_catalog_callno ON catalog(call_no);

CREATE TABLE IF NOT EXISTS cell_ranges(
  id INTEGER PRIMARY KEY,
  scope TEXT CHECK(scope IN ('side','cell')),
  side TEXT, cell_id TEXT,
  seg INTEGER,
  from_no TEXT, to_no TEXT, from_cutter TEXT, to_cutter TEXT,
  dir TEXT CHECK(dir IN ('lr','rl')),
  source TEXT CHECK(source IN ('official','observed','manual')),
  updated_at TEXT);

CREATE TABLE IF NOT EXISTS cell_ranges_anomaly(
  cell_id TEXT PRIMARY KEY,
  kind    TEXT,          -- 'inverted'(起点>终点) / 'gap'(与相邻格不衔接) / 'empty'(空位)
  detail  TEXT,
  noted_at TEXT);
"""


def connect(db_path=None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=False)  # FastAPI 线程池；写侧由 main._db_lock 串行
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection):
    conn.executescript(SCHEMA)
    # 轻量迁移：老库补列（SQLite 不支持 ADD COLUMN IF NOT EXISTS）
    for table, col, typ in (("items", "corrected_title", "TEXT"),):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
