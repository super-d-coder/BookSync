# -*- coding: utf-8 -*-
"""位置、拍摄、读数的 SQLite 实现，以及图片落盘。

三条纪律：
  1. 这一层**不做判断** —— 该不该拒、该不该入队是 service 的事
  2. 所有 SQL 只在这个文件里出现，`domain` 那边一行都没有
  3. `finish()` 必须是一个事务：落读数 + 降级旧结果 + 标记完成，
     少做一步 `idx_scans_one_done` 就会拒绝写入
"""
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from ...domain.stocktake.model.entity import (Action, Cell, Observation,
                                              RejectReason, Round, Scan)
from ...domain.stocktake.model.enums import ActionType, RejectCode, ScanStatus
from ...types.exception import DuplicateImageError


# ══════════════════════════════════════════════════════════
# 格位
# ══════════════════════════════════════════════════════════

class SqliteLocationRepository:
    _CELL_SQL = """
        SELECT c.cell_id, c.code, c.col_no, c.row_no,
               s.code AS side_code, k.stack_no, f.floor
        FROM cells c
        JOIN sides  s ON s.side_id  = c.side_id
        JOIN stacks k ON k.stack_id = s.stack_id
        LEFT JOIN floors f ON f.floor = k.floor
        WHERE {col} = ?
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def cell_by_code(self, code: str) -> Optional[Cell]:
        row = self.conn.execute(
            self._CELL_SQL.format(col="c.code"), (code.strip().upper(),)).fetchone()
        return self._to_cell(row) if row else None

    def cell_by_id(self, cell_id: int) -> Optional[Cell]:
        row = self.conn.execute(
            self._CELL_SQL.format(col="c.cell_id"), (int(cell_id),)).fetchone()
        return self._to_cell(row) if row else None

    def count_cells(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0])

    @staticmethod
    def _to_cell(row: sqlite3.Row) -> Cell:
        return Cell(
            cell_id=int(row["cell_id"]),
            code=str(row["code"]),
            stack_no=int(row["stack_no"]),
            side_code=str(row["side_code"]),
            col_no=int(row["col_no"]),
            row_no=int(row["row_no"]),
            floor=int(row["floor"]) if row["floor"] is not None else None,
        )


# ══════════════════════════════════════════════════════════
# 轮次 + 拍摄 + 读数
# ══════════════════════════════════════════════════════════

class SqliteScanRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ── 轮次 ──

    def current_round(self) -> Optional[Round]:
        row = self.conn.execute(
            "SELECT round_id, name, status, started_at, closed_at"
            " FROM rounds WHERE status='open' LIMIT 1").fetchone()
        if not row:
            return None
        return Round(round_id=int(row["round_id"]), name=str(row["name"]),
                     status=str(row["status"]), started_at=str(row["started_at"]),
                     closed_at=row["closed_at"])

    def open_round(self, name: str, at: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO rounds(name, status, started_at) VALUES(?, 'open', ?)",
            (name, at))
        self.conn.commit()
        return int(cur.lastrowid)

    # ── 拍摄 ──

    def create(self, scan: Scan) -> int:
        try:
            cur = self.conn.execute(
                "INSERT INTO scans(round_id, cell_id, operator, captured_at,"
                " image_path, image_sha256, status, reject_reasons)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (scan.round_id, scan.cell_id, scan.operator, scan.captured_at,
                 scan.image_path, scan.image_sha256, scan.status.value,
                 self._reasons_json(scan.reject_reasons)))
            self.conn.commit()
        except sqlite3.IntegrityError as e:
            # 唯一约束（同轮同图）要翻成业务异常，别把英文 SQL 报错丢给前端。
            # 走到这里说明 find_by_sha 预检没拦住 —— 两个请求同时提交同一张图。
            if "UNIQUE" in str(e).upper():
                old = self.find_by_sha(scan.round_id, scan.image_sha256)
                raise DuplicateImageError(old.scan_id if old and old.scan_id else -1) from e
            raise
        return int(cur.lastrowid)

    def get(self, scan_id: int) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.scan_id=?", (scan_id,)).fetchone()
        return self._to_scan(row) if row else None

    def find_by_sha(self, round_id: int, sha256: str) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.round_id=? AND s.image_sha256=?",
            (round_id, sha256)).fetchone()
        return self._to_scan(row) if row else None

    def mark_running(self, scan_id: int, at: str) -> None:
        self.conn.execute(
            "UPDATE scans SET status='running', locked_at=?, attempts=attempts+1"
            " WHERE scan_id=?", (at, scan_id))
        self.conn.commit()

    def finish(self, scan_id: int, observations: Sequence[Observation],
               elapsed_ms: int) -> None:
        """★ 三件事必须在同一个事务里，否则部分唯一索引会拒绝写入。"""
        scan = self.get(scan_id)
        if scan is None:
            raise ValueError(f"scan_id={scan_id} 不存在")
        try:
            # ① 同轮同格里旧的 done 退位（先做：它开启事务）
            self.conn.execute(
                "UPDATE scans SET status='superseded'"
                " WHERE round_id=? AND cell_id=? AND status='done' AND scan_id<>?",
                (scan.round_id, scan.cell_id, scan_id))
            # ② 落读数
            self.conn.executemany(
                "INSERT INTO observations(scan_id, x, cls_raw, cls_conf,"
                " cutter_raw, cutter_conf, title_raw, alternatives)"
                " VALUES(?,?,?,?,?,?,?,?)",
                [(scan_id, o.x, o.cls_raw, o.cls_conf, o.cutter_raw,
                  o.cutter_conf, o.title_raw,
                  json.dumps(list(o.alternatives), ensure_ascii=False) or None)
                 for o in observations])
            # ③ 本条完成
            self.conn.execute(
                "UPDATE scans SET status='done', elapsed_ms=?, locked_at=NULL"
                " WHERE scan_id=?", (elapsed_ms, scan_id))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def fail(self, scan_id: int, error: str) -> None:
        self.conn.execute(
            "UPDATE scans SET status='failed', error=?, locked_at=NULL WHERE scan_id=?",
            (error[:2000], scan_id))
        self.conn.commit()

    def reject(self, scan_id: int, reasons: Sequence[RejectReason]) -> None:
        self.conn.execute(
            "UPDATE scans SET status='rejected', cell_id=NULL, reject_reasons=?"
            " WHERE scan_id=?", (self._reasons_json(reasons), scan_id))
        self.conn.commit()

    def requeue(self, scan_id: int, cell_id: int) -> None:
        self.conn.execute(
            "UPDATE scans SET status='queued', cell_id=?, reject_reasons=NULL"
            " WHERE scan_id=?", (cell_id, scan_id))
        self.conn.commit()

    def observations_of(self, scan_id: int) -> Tuple[Observation, ...]:
        rows = self.conn.execute(
            "SELECT * FROM observations WHERE scan_id=? ORDER BY x", (scan_id,))
        return tuple(Observation(
            obs_id=int(r["obs_id"]), scan_id=int(r["scan_id"]), x=float(r["x"]),
            cls_raw=r["cls_raw"], cls_conf=r["cls_conf"],
            cutter_raw=r["cutter_raw"], cutter_conf=r["cutter_conf"],
            title_raw=r["title_raw"],
            alternatives=tuple(json.loads(r["alternatives"] or "[]")),
        ) for r in rows)

    def list_scans(self, round_id=None, status=None,
                   limit: int = 50, offset: int = 0):
        where, args = [], []
        if round_id is not None:
            where.append("s.round_id = ?")
            args.append(round_id)
        if status:
            where.append("s.status = ?")
            args.append(status)
        cond = (" WHERE " + " AND ".join(where)) if where else ""

        total = int(self.conn.execute(
            "SELECT COUNT(*) FROM scans s" + cond, args).fetchone()[0])
        rows = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id" + cond +
            " ORDER BY s.scan_id DESC LIMIT ? OFFSET ?",
            (*args, limit, offset)).fetchall()
        return tuple(self._to_scan(r) for r in rows), total

    def stats_of_many(self, scan_ids) -> dict:
        ids = [int(i) for i in scan_ids]
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT scan_id, COUNT(*) AS n,"
            f" SUM(CASE WHEN cls_raw IS NOT NULL THEN 1 ELSE 0 END) AS n_cls,"
            f" SUM(CASE WHEN cls_raw IS NOT NULL AND cutter_raw IS NOT NULL"
            f"          THEN 1 ELSE 0 END) AS n_full"
            f" FROM observations WHERE scan_id IN ({q}) GROUP BY scan_id", ids)
        return {int(r["scan_id"]): (int(r["n"]), int(r["n_cls"] or 0), int(r["n_full"] or 0))
                for r in rows}

    def status_counts(self, round_id: int) -> dict:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM scans WHERE round_id=? GROUP BY status",
            (round_id,))
        return {str(r["status"]): int(r["n"]) for r in rows}

    def list_rounds(self) -> Tuple[Round, ...]:
        rows = self.conn.execute(
            "SELECT round_id, name, status, started_at, closed_at"
            " FROM rounds ORDER BY round_id DESC")
        return tuple(Round(round_id=int(r["round_id"]), name=str(r["name"]),
                           status=str(r["status"]), started_at=str(r["started_at"]),
                           closed_at=r["closed_at"]) for r in rows)

    def close_round(self, round_id: int, at: str) -> None:
        self.conn.execute(
            "UPDATE rounds SET status='closed', closed_at=? WHERE round_id=?",
            (at, round_id))
        self.conn.commit()

    def done_cells(self, round_id: int) -> int:
        """同轮同格只有一条 done（部分唯一索引保证），所以 COUNT(*) 就是格数。"""
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM scans WHERE round_id=? AND status='done'",
            (round_id,)).fetchone()[0])

    def books_read(self, round_id: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM observations o"
            " JOIN scans s ON s.scan_id = o.scan_id"
            " WHERE s.round_id=? AND s.status='done' AND o.cls_raw IS NOT NULL",
            (round_id,)).fetchone()[0])

    def latest_done_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.round_id=? AND s.cell_id=? AND s.status='done'"
            " LIMIT 1", (round_id, cell_id)).fetchone()
        return self._to_scan(row) if row else None

    # ── 队列 ──

    def claim_next(self, at: str) -> Optional[Scan]:
        """原子领取：UPDATE ... RETURNING 保证两个 worker 不会抢到同一条。

        只改状态和锁定时间，**不在这里加 attempts** —— 重试计数由
        reading_service.mark_running 负责，一处加一次，免得领一次就算重试一次。"""
        row = self.conn.execute(
            "UPDATE scans SET status='running', locked_at=?"
            " WHERE scan_id = ("
            "   SELECT scan_id FROM scans WHERE status='queued'"
            "   ORDER BY scan_id LIMIT 1)"
            " RETURNING scan_id", (at,)).fetchone()
        self.conn.commit()
        if not row:
            return None
        return self.get(int(row["scan_id"]))

    def reclaim_stale(self, before: str) -> int:
        cur = self.conn.execute(
            "UPDATE scans SET status='queued', locked_at=NULL"
            " WHERE status='running'"
            "   AND (locked_at IS NULL OR locked_at < ?)", (before,))
        self.conn.commit()
        return cur.rowcount or 0

    def queue_depth(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM scans WHERE status='queued'").fetchone()[0])

    # ── 人工处置 ──

    def add_action(self, action: Action) -> int:
        cur = self.conn.execute(
            "INSERT INTO actions(scan_id, obs_id, type, corrected_call_no,"
            " operator, at, note, revokes) VALUES(?,?,?,?,?,?,?,?)",
            (action.scan_id, action.obs_id, action.type.value,
             action.corrected_call_no, action.operator, action.at,
             action.note, action.revokes))
        self.conn.commit()
        return int(cur.lastrowid)

    def actions_of_scan(self, scan_id: int) -> Tuple[Action, ...]:
        rows = self.conn.execute(
            "SELECT * FROM actions WHERE scan_id=? ORDER BY action_id", (scan_id,))
        return tuple(Action(
            action_id=int(r["action_id"]), scan_id=int(r["scan_id"]),
            obs_id=r["obs_id"], type=ActionType(r["type"]),
            corrected_call_no=r["corrected_call_no"], operator=r["operator"],
            at=str(r["at"]), note=r["note"], revokes=r["revokes"]) for r in rows)

    def reviewed_scan_ids(self, scan_ids) -> set:
        """有整格级有效处置（且没被 revoke）的 scan。

        判定口径：存在一条 obs_id 为空、type != revoke 的 action，
        并且没有任何一条 revoke 指向它。
        """
        ids = [int(i) for i in scan_ids]
        if not ids:
            return set()
        q = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT DISTINCT a.scan_id FROM actions a"
            f" WHERE a.scan_id IN ({q}) AND a.obs_id IS NULL AND a.type != 'revoke'"
            f"   AND NOT EXISTS (SELECT 1 FROM actions r"
            f"                   WHERE r.type='revoke' AND r.revokes = a.action_id)",
            ids)
        return {int(r["scan_id"]) for r in rows}

    # ── 内部 ──

    @staticmethod
    def _reasons_json(reasons: Sequence[RejectReason]) -> Optional[str]:
        if not reasons:
            return None
        return json.dumps([{"code": r.code.value, "message": r.message} for r in reasons],
                          ensure_ascii=False)

    @staticmethod
    def _to_scan(row: sqlite3.Row) -> Scan:
        raw = row["reject_reasons"]
        reasons: List[RejectReason] = []
        if raw:
            try:
                reasons = [RejectReason(code=RejectCode(d["code"]), message=d.get("message", ""))
                           for d in json.loads(raw)]
            except Exception:                       # 老数据格式不对时不要炸
                reasons = []
        keys = row.keys()
        return Scan(
            scan_id=int(row["scan_id"]), round_id=int(row["round_id"]),
            cell_id=row["cell_id"],
            cell_code=(row["cell_code"] if "cell_code" in keys else None),
            image_path=str(row["image_path"]), image_sha256=str(row["image_sha256"]),
            captured_at=str(row["captured_at"]),
            status=ScanStatus(row["status"]),
            operator=row["operator"], attempts=int(row["attempts"] or 0),
            reject_reasons=tuple(reasons), error=row["error"],
            elapsed_ms=row["elapsed_ms"],
        )


# ══════════════════════════════════════════════════════════
# 图片
# ══════════════════════════════════════════════════════════

class LocalFileStorage:
    """按内容哈希分桶：`ab/<sha256>.jpg`。同图只存一份，天然去重。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, content: bytes, suffix: str = ".jpg") -> str:
        sha = hashlib.sha256(content).hexdigest()
        rel = f"{sha[:2]}/{sha}{suffix}"
        p = self.root / rel
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content)
        return rel

    def read(self, rel_path: str) -> bytes:
        return (self.root / rel_path).read_bytes()

    def abspath(self, rel_path: str) -> str:
        return str(self.root / rel_path)
