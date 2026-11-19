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
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from ...domain.stocktake.model.entity import (Action, Cell, Observation,
                                              RejectReason, Round, Scan)
from ...domain.stocktake.model.enums import ActionType, RejectCode, ScanStatus
from ...domain.stocktake.model.valobj import (CellSnapshot, SeenText, SideInfo,
                                              SideReading)
from ...types.exception import DuplicateImageError, InvalidInputError


@contextmanager
def _atomic(conn: sqlite3.Connection):
    """一组写操作 + 一次 commit，中间不许别的线程插进来（见 LockedConnection.transaction）。

    连接不是 LockedConnection 时退化成普通事务（测试里可能传内存库）。
    """
    tx = getattr(conn, "transaction", None)
    if tx is not None:
        with tx():
            yield
        return
    try:
        yield
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _not_deleted(alias: str) -> str:
    """SQL 片段：排除「人标成已删除」的读数（`actions.type='deleted'` 且未被撤销）。

    `deleted` 是**只追加**的处置（2026-11-16 起，删除不再物理删行），
    所以"这一条还在不在"必须算一次 —— 不能只看有没有那一行 actions。
    撤销之后又会出现，这里自动跟着变（因为判的是"有没有未被撤销的 deleted"）。

    `alias` 是主查询里 observations 的别名；本文件里既有别名 `o` 也有直接用表名
    的写法，所以做成参数，不写死。
    """
    return (f" AND NOT EXISTS (SELECT 1 FROM actions dl"
            f" WHERE dl.obs_id={alias}.obs_id AND dl.type='deleted'"
            f" AND NOT EXISTS (SELECT 1 FROM actions rv"
            f" WHERE rv.type='revoke' AND rv.revokes=dl.action_id))")


def _frags_to_json(frags) -> Optional[str]:
    """书读到的全部文字 → JSON `[[x,text,score],...]`。

    不存空数组：NULL 和 `[]` 在语义上都是"没有原文可看"，
    统一成 NULL，省得前端要判两种"空"。
    """
    if not frags:
        return None
    return json.dumps([[round(f.x, 1), f.text, round(f.score, 3)] for f in frags],
                      ensure_ascii=False)


def _frags_from_json(s: Optional[str]) -> Tuple:
    """JSON → SeenText 元组。坏数据（被手改过 / 老格式）退回空元组，不炸整次查询。"""
    if not s:
        return ()
    try:
        raw = json.loads(s)
    except (ValueError, TypeError):
        return ()
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                out.append(SeenText(x=float(item[0]), text=str(item[1]),
                                    score=float(item[2]) if len(item) > 2 else 0.0))
            except (TypeError, ValueError):
                continue
    return tuple(out)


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

    def list_sides(self) -> Tuple[SideInfo, ...]:
        rows = self.conn.execute(self._SIDE_SQL + " ORDER BY k.stack_no, s.code").fetchall()
        return tuple(self._to_side(r) for r in rows)

    def side_by_code(self, side_code: str) -> Optional[SideInfo]:
        """按 `17B` 查一个面。查不到返回 None（不抛 NotFound —— 那是业务层的判断）。"""
        code = (side_code or "").strip().upper()
        if not code:
            return None
        # 用 HAVING 过滤（GROUP BY 之后），直接写表达式而不是别名 ——
        # 别名在 HAVING 里的可用性依赖 SQLite 的扩展行为，表达式没有这个疑问。
        rows = self.conn.execute(
            self._SIDE_SQL + " HAVING k.stack_no || s.code = ?", (code,)).fetchall()
        return self._to_side(rows[0]) if rows else None

    # 面的公共查询体。**列顺序是契约**：`_to_side` 按位置读，不依赖列名 ——
    # 实测线上出现过同一行按列名取值报 `IndexError: tuple index out of range`，
    # 而同一份代码在本地连跑三次都正常。返回的是 sqlite3.Row 还是别的行对象
    # 不该由业务代码去猜；位置索引对两种都成立（SQL 列序就在下面这 5 个）。
    _SIDE_SQL = (
        "SELECT k.stack_no || s.code AS side_code, k.stack_no, s.code,"
        "       f.floor, COUNT(c.cell_id) AS n"
        " FROM sides s"
        " JOIN stacks k ON k.stack_id = s.stack_id"
        " LEFT JOIN cells c ON c.side_id = s.side_id"
        " LEFT JOIN floors f ON f.floor = k.floor"
        " GROUP BY s.side_id")

    @staticmethod
    def _to_side(r) -> SideInfo:
        vals = tuple(r)                     # Row 和 tuple 都能这么取
        side_code, stack_no, side, floor, n = vals[:5]
        return SideInfo(side_code=str(side_code),
                        stack_no=int(stack_no),
                        side=str(side),
                        floor=int(floor) if floor is not None else None,
                        cells_total=int(n))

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
                "INSERT INTO scans(round_id, cell_id, manual_cell_id, operator,"
                " captured_at, image_path, image_sha256, status, reject_reasons)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (scan.round_id, scan.cell_id, scan.cell_id, scan.operator,
                 scan.captured_at, scan.image_path, scan.image_sha256,
                 scan.status.value, self._reasons_json(scan.reject_reasons)))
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
        if row is None:
            return None
        # 2026-11-07：扫到过一条 `TypeError: int() argument ... not 'NoneType'`，
        # 栈落在 `_to_scan` 的 `int(row["scan_id"])`。可这列是主键、不可能为空，
        # 开发库也复现不出来 —— 说明是**某一行数据真的缺 scan_id**（或者是别的
        # 查询把行喂错了）。这里把整行打出来，下次一看就知道是哪条：
        #     [scan] 缺 scan_id 的行：{'round_id': …, 'image_path': …}
        # 同时**返回 None（→404）而不是 500** —— 一条脏行不该让整个详情页崩掉。
        if "scan_id" not in row.keys() or row["scan_id"] is None:
            log.error("scan 行缺 scan_id（查询 id=%r）：%s", scan_id,
                      dict(zip(row.keys(), tuple(row))))
            return None
        return self._to_scan(row)

    def find_by_sha(self, round_id: int, sha256: str) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.round_id=? AND s.image_sha256=?",
            (round_id, sha256)).fetchone()
        return self._to_scan(row) if row else None

    def purge_void(self, scan_id: int) -> bool:
        """删掉一条"作废 + 一条读数都没有"的拍摄（见端口注释）。

        `WORSE_RETAKE` 作废的那条就是这个形状：`finish()` 里提前 return，
        读数根本没落库。它占着 `UNIQUE(round_id, image_sha256)`，
        人不删它就再也传不进同一张图。
        """
        with _atomic(self.conn):
            n = self.conn.execute(
                "SELECT count(*) FROM observations WHERE scan_id=?",
                (scan_id,)).fetchone()[0]
            if int(n or 0) > 0:
                return False                      # 有读数 = 证据，不删
            row = self.conn.execute(
                "SELECT status FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
            if row is None or str(row[0]) != "superseded":
                return False
            self.conn.execute("DELETE FROM scans WHERE scan_id=?", (scan_id,))
        return True

    def mark_running(self, scan_id: int, at: str) -> None:
        self.conn.execute(
            "UPDATE scans SET status='running', locked_at=?, attempts=attempts+1"
            " WHERE scan_id=?", (at, scan_id))
        self.conn.commit()

    def finish(self, scan_id: int, observations: Sequence[Observation],
               elapsed_ms: int) -> None:
        """★ 三件事必须在同一个事务里，否则部分唯一索引会拒绝写入。

        "同一个事务"是**真的原子**：不是三条各自 commit 的语句，
        而是整段拿住连接锁（`_atomic`）。两个线程曾同时在写同一个 sqlite 连接，
        中间一次 commit 就能把"旧结果已降级、新结果还没落"的中间态提交出去。

        ★ 2026-11-07：**重拍不再无条件顶掉上一次**。
        新结果"读出完整索书号"的本数比旧结果少时，旧的保持 `done`、
        新的标 `superseded` 并写明原因（读数不落库）。
        现场重拍多半是因为上一张漏书/模糊，但第二次经常拍得更差 ——
        差的那次把好的顶掉之后，这一格就只剩垃圾；新读数还可能指向别的格，
        整格直接变空（HANDOFF §5 记过这个例子）。
        """
        scan = self.get(scan_id)
        if scan is None:
            raise ValueError(f"scan_id={scan_id} 不存在")

        prev = self.conn.execute(
            "SELECT scan_id FROM scans WHERE round_id=? AND cell_id=?"
            " AND status='done' AND scan_id<>? ORDER BY scan_id DESC LIMIT 1",
            (scan.round_id, scan.cell_id, scan_id)).fetchone()
        if prev is not None:
            # ⚠ 2026-11-09 改判据（主人定的口径："读数多为优先，读数一样比待处理少的"）。
            #
            # 旧判据只比"完整索书号个数"，而且 `old_full` 算的是**全部**读数
            # （含 `source='manual'` 的人工补录）。结果就是：
            #   scan 77 旧结果 = 34 条 ocr（33 个读全）+ 1 条人工补录 = 34 个完整；
            #   重拍新结果 = 38 条 ocr（33 个读全）—— 多认出 4 本，
            #   却因为 33 < 34 被判"更差"，**整条 38 本全丢**（scan 79 实测踩到）。
            #
            # 现在按 (读数条数, -缺号条数) 比：先看谁读得多，再看谁缺号少。
            # 只算 `source='ocr'` —— 补录是人后加的，不是"上一次识别的成绩"，
            # 否则人补一本，之后所有重拍都赢不了它。
            new_n = len(observations)
            new_todo = sum(1 for o in observations
                           if not (o.cls_raw and o.cutter_raw))
            row = self.conn.execute(
                "SELECT count(*) AS n,"
                " COALESCE(SUM(CASE WHEN cls_raw IS NULL OR cls_raw=''"
                " OR cutter_raw IS NULL OR cutter_raw='' THEN 1 ELSE 0 END), 0)"
                " FROM observations o WHERE o.scan_id=? AND o.source='ocr'"
                + _not_deleted("o"),
                (int(prev[0]),)).fetchone()
            # 按位置取（不按列名）：线上出现过 Row 按列名报 IndexError 的事故。
            old_n = int(row[0] or 0)
            old_todo = int(row[1] or 0)
            if (new_n, -new_todo) < (old_n, -old_todo):
                with _atomic(self.conn):
                    self.conn.execute(
                        "UPDATE scans SET status='superseded', locked_at=NULL,"
                        " reject_reasons=? WHERE scan_id=?",
                        (self._reasons_json([RejectReason(
                            RejectCode.WORSE_RETAKE,
                            f"这次读到 {new_n} 本（缺号 {new_todo} 本），"
                            f"上一次读到 {old_n} 本（缺号 {old_todo} 本）——"
                            f" 这一次更差，已保留上一次的结果。"
                            f"真觉得这次更准（比如书被拿走了），去复核页手动处理这一格。")]),
                         scan_id))
                return

        with _atomic(self.conn):
            # ① 同轮同格里旧的 done 退位（先做：它开启事务）
            self.conn.execute(
                "UPDATE scans SET status='superseded'"
                " WHERE round_id=? AND cell_id=? AND status='done' AND scan_id<>?",
                (scan.round_id, scan.cell_id, scan_id))
            # ② 落读数
            self.conn.executemany(
                "INSERT INTO observations(scan_id, x, cls_raw, cls_conf,"
                " cutter_raw, cutter_conf, volume_raw, title_raw, alternatives, outline,"
                " fragments)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [(scan_id, o.x, o.cls_raw, o.cls_conf, o.cutter_raw,
                  o.cutter_conf, o.volume_raw, o.title_raw,
                  json.dumps(list(o.alternatives), ensure_ascii=False) or None,
                  json.dumps([list(p) for p in o.outline]) if o.outline else None,
                  _frags_to_json(o.fragments))
                 for o in observations])
            # ③ 本条完成
            self.conn.execute(
                "UPDATE scans SET status='done', elapsed_ms=?, locked_at=NULL"
                " WHERE scan_id=?", (elapsed_ms, scan_id))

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

    def supersede(self, scan_id: int, reasons: Sequence[RejectReason] = ()) -> None:
        """把一条拍摄直接作废（同格被拍了两次、内容一致时用）。

        和 `finish` 里"旧 done 退位"是同一件事，只是这次退位的是**新的**那条：
        内容一致就没必要重算一遍，留旧的（旧的可能已经被人复核过）。
        """
        self.conn.execute(
            "UPDATE scans SET status='superseded', reject_reasons=? WHERE scan_id=?",
            (self._reasons_json(reasons), scan_id))
        self.conn.commit()

    def reject_conflict(self, scan_id: int, reasons: Sequence[RejectReason]) -> None:
        """标成「格号有争议」—— **保留 cell_id**（`reject` 会把它清空）。

        为什么不复用 `reject`：清空格号之后，这条扫描就不属于任何面了，
        面页的「异常」里看不到，人回电脑前根本找不到它。冲突的图是好的，
        缺的只是"它到底属于哪一格"，所以位置先留着，等人在管理端改。
        """
        self.conn.execute(
            "UPDATE scans SET status='rejected', reject_reasons=? WHERE scan_id=?",
            (self._reasons_json(reasons), scan_id))
        self.conn.commit()

    def set_done(self, scan_id: int) -> None:
        """把一条 rejected 的拍摄恢复成 done。

        只给一种情况用：读数本来就在（`CELL_CONFLICT`），人刚在管理端指定了格号。
        这时候重跑识别毫无意义 —— 图没变、结果也不会变。
        调用方必须已经确认过目标格没有别的 done，否则部分唯一索引会拒。
        """
        self.conn.execute(
            "UPDATE scans SET status='done', reject_reasons=NULL WHERE scan_id=?",
            (scan_id,))
        self.conn.commit()

    def field_candidates(self, round_id: int, side: Optional[str] = None) -> Tuple[dict, ...]:
        rows = self.conn.execute("""
            WITH valid AS (
                SELECT a.* FROM actions a
                WHERE a.type != 'revoke' AND NOT EXISTS (
                    SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.action_id)
            )
            SELECT o.obs_id, o.scan_id, o.x, o.cls_raw, o.cutter_raw,
                   o.volume_raw, o.title_raw, c.code AS cell_code,
                   k.stack_no || si.code AS side_code,
                   (SELECT v.type FROM valid v WHERE v.obs_id=o.obs_id
                    ORDER BY v.action_id DESC LIMIT 1) AS action_type,
                   (SELECT v.action_id FROM valid v WHERE v.obs_id=o.obs_id
                    ORDER BY v.action_id DESC LIMIT 1) AS action_id,
                   (SELECT v.corrected_call_no FROM valid v WHERE v.obs_id=o.obs_id
                    AND v.type IN ('correct','wrong_shelf')
                    AND v.corrected_call_no IS NOT NULL ORDER BY v.action_id DESC LIMIT 1)
                    AS corrected_call_no
            FROM observations o JOIN scans s ON s.scan_id=o.scan_id
            JOIN cells c ON c.cell_id=s.cell_id
            JOIN sides si ON si.side_id=c.side_id JOIN stacks k ON k.stack_id=si.stack_id
            WHERE s.round_id=? AND s.status='done'
              AND (? IS NULL OR k.stack_no || si.code=?)
              AND EXISTS (SELECT 1 FROM actions a WHERE a.obs_id=o.obs_id AND a.type='unreadable')
              AND NOT EXISTS (SELECT 1 FROM valid v
                               WHERE v.obs_id=o.obs_id AND v.type='deleted')
            ORDER BY k.stack_no, si.code, c.col_no, c.row_no, o.x, o.obs_id
        """, (round_id, side, side)).fetchall()
        return tuple(dict(r) for r in rows)

    def observations_of(self, scan_id: int) -> Tuple[Observation, ...]:
        rows = self.conn.execute(
            "SELECT * FROM observations WHERE scan_id=? ORDER BY x", (scan_id,))
        return tuple(Observation(
            obs_id=int(r["obs_id"]), scan_id=int(r["scan_id"]), x=float(r["x"]),
            cls_raw=r["cls_raw"], cls_conf=r["cls_conf"],
            cutter_raw=r["cutter_raw"], cutter_conf=r["cutter_conf"],
            volume_raw=r["volume_raw"],
            title_raw=r["title_raw"],
            source=r["source"] or "ocr",
            alternatives=tuple(json.loads(r["alternatives"] or "[]")),
            # 老数据 / real 引擎没有四边形 → 空元组，前端按"画不了"处理
            outline=tuple((float(p[0]), float(p[1]))
                          for p in json.loads(r["outline"] or "[]")),
            # 老数据这一列是 NULL（那时读到了也没落）→ 空元组，前端降级
            fragments=_frags_from_json(r["fragments"]),
        ) for r in rows)

    def add_observation(self, scan_id: int, x: float,
                        cls: Optional[str], cutter: Optional[str],
                        volume: Optional[str], title: Optional[str],
                        source: str = "manual") -> int:
        cur = self.conn.execute(
            "INSERT INTO observations(scan_id, x, cls_raw, cutter_raw, volume_raw,"
            " title_raw, alternatives, outline, source)"
            " VALUES(?,?,?,?,?,?,'[]','[]',?)",
            (scan_id, x, cls, cutter, volume, title, source))
        self.conn.commit()
        return int(cur.lastrowid)

    def observation_source(self, obs_id: int) -> Optional[str]:
        row = self.conn.execute(
            "SELECT source FROM observations WHERE obs_id=?", (obs_id,)).fetchone()
        return (row["source"] or "ocr") if row else None

    def next_x(self, scan_id: int, after_obs_id: Optional[int] = None) -> float:
        """补录的书排在哪：给了 after_obs_id 就插在它和下一本**中间**，否则排最后。

        为什么要插中间：漏读的书在架上是**有位置**的（夹在 Z354 和 Z356 之间）。
        一律补到最后，人核对时顺序全乱 —— 中间那本凭空跑到末尾，
        后面每一本的相对位置都错一位（2026-11-05 负责人提的）。
        用中点还有个好处：连续补录两本，第二本会落在第一本后面，不会抢位置。
        """
        if after_obs_id:
            row = self.conn.execute(
                "SELECT x FROM observations WHERE obs_id=? AND scan_id=?",
                (after_obs_id, scan_id)).fetchone()
            if row is not None:
                x0 = float(row["x"])
                nxt = self.conn.execute(
                    "SELECT MIN(x) AS nx FROM observations WHERE scan_id=? AND x>?",
                    (scan_id, x0)).fetchone()
                if nxt is not None and nxt["nx"] is not None:
                    return (x0 + float(nxt["nx"])) / 2.0
                return x0 + 1.0          # 它本来就是最后一本
        row = self.conn.execute(
            "SELECT COALESCE(MAX(x), 0) AS mx FROM observations WHERE scan_id=?",
            (scan_id,)).fetchone()
        return float(row["mx"]) + 1.0

    def round_read_stats(self, round_id: int) -> dict:
        """本轮读数统计：{'total': 总条数, 'ok': 识别正确条数}。

        **"识别正确"的定义（负责人 2026-11-05 定）**，四条全满足才算：
          1. 读全了（分类号 + 种次号都有）—— 只有分类号的残号不算；
          2. 没被人改过号（`correct` 且未被撤销）—— 改号 = 人核对书标后发现识别错了；
          3. 没被标「读不出」（`unreadable` 且未撤销）—— 那是"读不出来"，不是"读对了"；
          4. 是引擎读出来的（`source='ocr'`）—— 补录的书是人加的，不算识别的功劳，
             也不能进分母。

        这样**人工一改号，ok 就掉、total 不变**，界面上的识别率会当场下降 ——
        这是它和 `is_complete`（只表示读全）最根本的区别。
        """
        row = self.conn.execute(
            """
            WITH live AS (          -- 没被撤销的处置
              SELECT a.action_id, a.obs_id, a.type
                FROM actions a
               WHERE NOT EXISTS (SELECT 1 FROM actions r
                                  WHERE r.type='revoke' AND r.revokes=a.action_id)
            )
            SELECT
              COUNT(*) AS total,
              COALESCE(SUM(CASE
                WHEN o.cls_raw IS NOT NULL AND o.cls_raw <> ''
                 AND o.cutter_raw IS NOT NULL AND o.cutter_raw <> ''
                 AND NOT EXISTS (SELECT 1 FROM live l
                                  WHERE l.obs_id=o.obs_id AND l.type='correct')
                 AND NOT EXISTS (SELECT 1 FROM live l
                                  WHERE l.obs_id=o.obs_id AND l.type='unreadable')
                THEN 1 ELSE 0 END), 0) AS ok
              FROM observations o
              JOIN scans s ON s.scan_id = o.scan_id
             WHERE s.round_id = ? AND s.status = 'done' AND o.source = 'ocr'
            """ + _not_deleted("o"),
            (round_id,)).fetchone()
        return {"total": int(row["total"] or 0), "ok": int(row["ok"] or 0)}

    def done_cells_by_side(self, round_id: int) -> dict:
        """本轮每个面有几个格**已经有结论**：{'21A': 12, ...}。一次查完 130 个面。

        两种都算：
          · 有 done 的拍摄（正常路径）
          · 人眼看是空架、根本没拍（`actions.type='empty'`，scan_id 为空）

        第二种必须算进来，否则一面里只要有一格是"没拍就置空"，
        `cells_done` 永远凑不满 → 这一面永远显示"拍完才能对账"，
        而那格恰恰是已经给出结论的。
        """
        rows = self.conn.execute(
            "SELECT k.stack_no || sd.code AS side, COUNT(*) AS n"
            " FROM scans s"
            " JOIN cells c ON c.cell_id = s.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " WHERE s.round_id = ? AND s.status = 'done'"
            " GROUP BY side", (round_id,))
        by_side = {str(r["side"]): int(r["n"]) for r in rows}

        # 没拍就下的空架结论。已经有 done 拍摄的格不算 —— 有了真实读数，
        # 旧结论自动作废（记录留着可审计，但不参与统计）。
        rows = self.conn.execute(
            "SELECT k.stack_no || sd.code AS side, COUNT(DISTINCT a.cell_id) AS n"
            " FROM actions a"
            " JOIN cells c ON c.cell_id = a.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " WHERE a.round_id = ? AND a.scan_id IS NULL AND a.obs_id IS NULL"
            "   AND a.type = 'empty'"
            "   AND NOT EXISTS (SELECT 1 FROM actions r"
            "                   WHERE r.type = 'revoke' AND r.revokes = a.action_id)"
            "   AND NOT EXISTS (SELECT 1 FROM scans s"
            "                   WHERE s.cell_id = c.cell_id AND s.round_id = ?"
            "                     AND s.status = 'done')"
            " GROUP BY side", (round_id, round_id))
        for r in rows:
            by_side[str(r["side"])] = by_side.get(str(r["side"]), 0) + int(r["n"])
        return by_side

    def reviewed_cells_by_side(self, round_id: int) -> dict:
        """本轮每个面**人给过整格结论**的有几格：{'34B': 12, ...}。一次查完。

        口径与 `cells_of_side` 一致：
          · 结论挂在**当前那条 done 拍摄**上（confirm 看完 / empty 空架）。
            `AND s.status='done'` 不能省 —— 重拍之后旧 done 会变 superseded，
            不筛状态就会把"上一张图上的确认"继续算成本轮已复核（数字偏大）。
          · 没拍就置空的格（scan_id 为空）也算，但**只在这一格没有 done 拍摄时**。
        """
        rows = self.conn.execute(
            "SELECT k.stack_no || sd.code AS side, COUNT(DISTINCT c.cell_id) AS n"
            " FROM actions a"
            " JOIN scans s ON s.scan_id = a.scan_id"
            " JOIN cells c ON c.cell_id = s.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " WHERE s.round_id = ? AND s.status = 'done'"
            "   AND a.obs_id IS NULL AND a.type IN ('confirm','empty')"
            "   AND NOT EXISTS (SELECT 1 FROM actions r"
            "                   WHERE r.type = 'revoke' AND r.revokes = a.action_id)"
            " GROUP BY side", (round_id,))
        by_side = {str(r["side"]): int(r["n"]) for r in rows}

        rows = self.conn.execute(
            "SELECT k.stack_no || sd.code AS side, COUNT(DISTINCT a.cell_id) AS n"
            " FROM actions a"
            " JOIN cells c ON c.cell_id = a.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " WHERE a.round_id = ? AND a.scan_id IS NULL AND a.obs_id IS NULL"
            "   AND a.type = 'empty'"
            "   AND NOT EXISTS (SELECT 1 FROM actions r"
            "                   WHERE r.type = 'revoke' AND r.revokes = a.action_id)"
            "   AND NOT EXISTS (SELECT 1 FROM scans s"
            "                   WHERE s.cell_id = c.cell_id AND s.round_id = ?"
            "                     AND s.status = 'done')"
            " GROUP BY side", (round_id, round_id))
        for r in rows:
            by_side[str(r["side"])] = by_side.get(str(r["side"]), 0) + int(r["n"])
        return by_side

    def readings_of_side(self, round_id: int, stack_no: int, side_code: str):
        """一面所有格「本轮最新 done」的读数，一次查完。**已合并人工处置。**

        依赖 idx_scans_one_done：同轮同格只有一条 done，所以不用再挑最新。

        为什么要把 actions 并进来：人对着一堆读错的号改了半天，如果对账还拿
        `cls_raw` 去比，结果是「改对的号报缺失 + 原来的错号报多出」——
        复核白做，而且数字看着更糟。对账的输入必须是复核之后的值。

        「有效处置」的口径与 reviewed_scan_ids 一致：
        最近一条 type != 'revoke' 且没被任何 revoke 指向的记录。

        `corrected` 单独取「最近一条有效改号」，不能从上面那条 join 里拿：
        先改号再确认时，最近一条处置是 confirm（没有号），
        从这里取就会退回引擎原文，对账结果变成"新号缺失 + 旧号多出"。
        """
        rows = self.conn.execute(
            "SELECT o.cls_raw, o.cutter_raw, c.code AS cell_code,"
            "       a.type AS act_type, a3.corrected_call_no AS corrected"
            " FROM observations o"
            " JOIN scans s ON s.scan_id = o.scan_id"
            " JOIN cells c ON c.cell_id = s.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " LEFT JOIN actions a ON a.action_id = ("
            "   SELECT a2.action_id FROM actions a2"
            "   WHERE a2.obs_id = o.obs_id AND a2.type <> 'revoke'"
            "     AND NOT EXISTS (SELECT 1 FROM actions r"
            "                     WHERE r.type = 'revoke' AND r.revokes = a2.action_id)"
            "   ORDER BY a2.action_id DESC LIMIT 1)"
            " LEFT JOIN actions a3 ON a3.action_id = ("
            "   SELECT a4.action_id FROM actions a4"
            "   WHERE a4.obs_id = o.obs_id AND a4.type IN ('correct','wrong_shelf')"
            "     AND a4.corrected_call_no IS NOT NULL"
            "     AND NOT EXISTS (SELECT 1 FROM actions r2"
            "                     WHERE r2.type = 'revoke' AND r2.revokes = a4.action_id)"
            "   ORDER BY a4.action_id DESC LIMIT 1)"
            " WHERE s.round_id = ? AND s.status = 'done'"
            "   AND k.stack_no = ? AND sd.code = ?"
            # 被人标成「已删除」的读数不进对账（a = 这一条最近一条有效处置）
            "   AND (a.type IS NULL OR a.type <> 'deleted')"
            " ORDER BY c.col_no, c.row_no, o.x",
            (round_id, stack_no, side_code))
        return tuple(SideReading(
            cell_code=str(r["cell_code"]), cls=r["cls_raw"], cutter=r["cutter_raw"],
            action=(str(r["act_type"]) if r["act_type"] is not None else None),
            corrected=r["corrected"]) for r in rows)

    def export_readings(self, round_id: int, side_code=None):
        """导出用的逐本读数：一本一行，**不去重、不合并复本**。

        为什么不去重：同一格有复本（同索书号多本）是正常的，合并就等于
        把"这格有 3 本一样的书"改写成"有 1 本"。这张表是给人拿去架上核对的，
        不是做种数统计 —— 种数统计走 `readings_of_side`。

        "不去重"说的是**复本**；同一格的**多次拍摄**只取最近一次，
        两条口径别混（见下面 WHERE 里的注释）。
        """
        rows = self.conn.execute(
            "SELECT k.stack_no || sd.code AS side_code,"
            "       c.code AS cell_code, c.col_no, c.row_no,"
            "       o.obs_id, o.scan_id, o.x,"
            "       o.cls_raw, o.cutter_raw, o.volume_raw, o.title_raw, o.source,"
            "       s.status AS scan_status, s.captured_at, s.operator,"
            "       a3.corrected_call_no AS corrected,"
            "       a.type AS act_type"
            " FROM observations o"
            " JOIN scans s ON s.scan_id = o.scan_id"
            " JOIN cells c ON c.cell_id = s.cell_id"
            " JOIN sides sd ON sd.side_id = c.side_id"
            " JOIN stacks k ON k.stack_id = sd.stack_id"
            " LEFT JOIN actions a ON a.action_id = ("
            "   SELECT a2.action_id FROM actions a2"
            "   WHERE a2.obs_id = o.obs_id AND a2.type <> 'revoke'"
            "     AND NOT EXISTS (SELECT 1 FROM actions r"
            "                     WHERE r.type = 'revoke' AND r.revokes = a2.action_id)"
            "   ORDER BY a2.action_id DESC LIMIT 1)"
            " LEFT JOIN actions a3 ON a3.action_id = ("
            "   SELECT a4.action_id FROM actions a4"
            "   WHERE a4.obs_id = o.obs_id AND a4.type IN ('correct','wrong_shelf')"
            "     AND a4.corrected_call_no IS NOT NULL"
            "     AND NOT EXISTS (SELECT 1 FROM actions r2"
            "                     WHERE r2.type = 'revoke' AND r2.revokes = a4.action_id)"
            "   ORDER BY a4.action_id DESC LIMIT 1)"
            " WHERE s.round_id = ?"
            # **一个格只导一份**：同一格先后拍过好几次时，只取最近一次完成的拍摄。
            # 旧的那份（含 superseded）一行都不出 —— 否则清单里同一格会出现好几套
            # 互相矛盾的读数，人拿着表没法核对。（主人 2026-11-05 定）
            #
            # 注意 `reject()` 会把 cell_id 置空，所以带 cell_id 的 rejected 拍摄
            # 根本走不到这条 SQL 里 —— 想让"格号有争议但读到了"的书进清单，
            # 得先给它一个可用的格号（manual_cell_id），那是另一件事。
            "   AND s.scan_id = (SELECT MAX(s2.scan_id) FROM scans s2"
            "                    WHERE s2.round_id = s.round_id"
            "                      AND s2.cell_id = s.cell_id"
            "                      AND s2.status = 'done')"
            # 检测到书脊、但一个字都没读出来的，**不算一本书**（主人 2026-11-05 定）：
            # 它在清单里就是一行空行，谁也看不出那是什么。要的是"至少读出了
            # 索书号的某一截"。真正读不出的书由复核页标「读不出」，不靠这里兜。
            #
            # 例外（2026-11-07）：复核页「看不清 · 待核查」补的书（`source='manual'`）
            # 一个字都没有，但那是**人确认过"这有一本书"**，性质跟机器没读到不同。
            # 把它滤掉，清单的本数就和界面/对账对不上，第二趟也没法拿着表去补号。
            "   AND (TRIM(COALESCE(o.cls_raw, '')) <> ''"
            "        OR TRIM(COALESCE(o.cutter_raw, '')) <> ''"
            "        OR o.source = 'manual')"
            "   AND (? IS NULL OR k.stack_no || sd.code = ?)"
            # 被人标成「已删除」的不导出（a = 这一条最近一条有效处置）
            "   AND (a.type IS NULL OR a.type <> 'deleted')"
            " ORDER BY k.stack_no, sd.code, c.col_no, c.row_no, o.x, o.obs_id",
            (round_id, side_code, side_code))
        return tuple(dict(r) for r in rows)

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
            f" FROM observations o WHERE o.scan_id IN ({q})"
            + _not_deleted("o")
            + " GROUP BY o.scan_id", ids)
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

    def delete_round(self, round_id: int) -> bool:
        """删一个**空轮次**（一条拍摄、一条处置都没有）。有数据一律不删，返回 False。

        为什么有数据就不许删：删轮次会连带删掉这一轮所有拍摄、读数、改号记录 ——
        那是清点证据。删掉之后就说不清"当时读到了什么、谁改的号"，
        复核记录等于白做。有数据只能「关轮」，历史留着。
        """
        n_scan = int(self.conn.execute(
            "SELECT COUNT(*) FROM scans WHERE round_id=?", (round_id,)).fetchone()[0])
        n_act = int(self.conn.execute(
            "SELECT COUNT(*) FROM actions WHERE round_id=?", (round_id,)).fetchone()[0])
        if n_scan or n_act:
            return False
        cur = self.conn.execute("DELETE FROM rounds WHERE round_id=?", (round_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def done_cells(self, round_id: int) -> int:
        """同轮同格只有一条 done（部分唯一索引保证），所以 COUNT(*) 就是格数。"""
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM scans WHERE round_id=? AND status='done'",
            (round_id,)).fetchone()[0])

    def books_read(self, round_id: int) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM observations o"
            " JOIN scans s ON s.scan_id = o.scan_id"
            " WHERE s.round_id=? AND s.status='done' AND o.cls_raw IS NOT NULL"
            + _not_deleted("o"),
            (round_id,)).fetchone()[0])

    def latest_done_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.round_id=? AND s.cell_id=? AND s.status='done'"
            " LIMIT 1", (round_id, cell_id)).fetchone()
        return self._to_scan(row) if row else None

    def latest_scan_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        row = self.conn.execute(
            "SELECT s.*, c.code AS cell_code FROM scans s"
            " LEFT JOIN cells c ON c.cell_id = s.cell_id"
            " WHERE s.round_id=? AND s.cell_id=?"
            " ORDER BY s.scan_id DESC LIMIT 1", (round_id, cell_id)).fetchone()
        return self._to_scan(row) if row else None

    def current_scan_of_cell(self, round_id: int, cell_id: int) -> Optional[Scan]:
        """这一格**现在算数**的那次拍摄 —— 与 `cells_of_side.pick` 同一条规则。

        1. 最新一条还在 queued/running → 就是它（人刚拍完，必须看见"在识别"）
        2. 否则取最新 done（重拍拍糊了不该把好结果顶掉）
        3. 一条 done 都没有才退回最新一条（rejected/failed 显示成"异常"）

        为什么单独抽出来：`cell_now` 原来是"done 优先"，`cells_of_side` 是
        "新版优先"，两处口径不一致 —— 表现就是"刚拍完点进复核页，看到的是上一次
        的读数"。规则只许有一份实现，改这里就两边一起变。
        """
        latest = self.latest_scan_of_cell(round_id, cell_id)
        if latest is None:
            return None
        if latest.status in (ScanStatus.QUEUED, ScanStatus.RUNNING):
            return latest
        done = self.latest_done_of_cell(round_id, cell_id)
        return done or latest

    def cells_of_side(self, round_id: int, stack_no: int,
                      side_code: str) -> Tuple[CellSnapshot, ...]:
        """一面的全部格 + 本轮状态。3 条查询，在内存里聚合。

        为什么从 `cells` 出发而不是从 `scans`：没拍过的格在 scans 里不存在，
        从 scans 反推就会把"待拍摄"的格漏掉 —— 而那恰恰是网格上最多的那些。
        """
        rows = self.conn.execute(
            "SELECT c.cell_id, c.code, c.col_no, c.row_no,"
            "       s.scan_id, s.status, s.captured_at"
            " FROM cells c"
            " JOIN sides  sd ON sd.side_id = c.side_id"
            " JOIN stacks k  ON k.stack_id = sd.stack_id"
            " LEFT JOIN scans s ON s.cell_id = c.cell_id AND s.round_id = ?"
            " WHERE k.stack_no = ? AND sd.code = ?"
            " ORDER BY c.col_no, c.row_no, s.scan_id",
            (round_id, stack_no, side_code)).fetchall()
        if not rows:
            return ()

        order: List[int] = []
        base = {}
        shots = {}
        for r in rows:
            cid = int(r["cell_id"])
            if cid not in base:
                base[cid] = (str(r["code"]), int(r["col_no"]), int(r["row_no"]))
                shots[cid] = []
                order.append(cid)
            if r["scan_id"] is not None:
                shots[cid].append((int(r["scan_id"]), str(r["status"]), r["captured_at"]))

        def pick(items):
            """这一格"算数"的那次拍摄。

            三条规则，顺序不能换：
            1. **最新一条还在 queued/running → 就用它** —— 人刚拍完必须能看见
               "这一格在识别"，否则界面一直显示旧结果，看起来像没拍上。
               （2026-10-30 修：以前是 done 优先，重拍后新记录永远不出现）
            2. 否则取最新 done —— 重拍拍糊了（rejected）不该把好结果顶掉。
            3. 一条 done 都没有才退回最新一条，让 rejected/failed 显示成"异常"。
            """
            if not items:
                return None
            latest = max(items, key=lambda x: x[0])
            if latest[1] in ("queued", "running"):
                return latest
            done = [x for x in items if x[1] == "done"]
            return max(done or items, key=lambda x: x[0])

        picked = {cid: pick(items) for cid, items in shots.items()}
        has_done = {cid: any(st == "done" for _, st, _ in items)
                    for cid, items in shots.items()}
        need = [p[0] for p in picked.values() if p]
        obs_of: dict = {}
        types_of: dict = {}
        confirmed: set = set()
        emptied: set = set()
        # 没拍就下的"空架"结论：scan_id 为空，只能按 cell_id 认
        empty_cells: set = set()
        if order:
            ph2 = ",".join("?" * len(order))
            for r in self.conn.execute(
                    f"SELECT a.cell_id FROM actions a"
                    f" WHERE a.cell_id IN ({ph2}) AND a.type = 'empty'"
                    f"   AND a.obs_id IS NULL"
                    f"   AND NOT EXISTS (SELECT 1 FROM actions r"
                    f"                   WHERE r.type = 'revoke'"
                    f"                     AND r.revokes = a.action_id)", order):
                empty_cells.add(int(r["cell_id"]))
        if need:
            ph = ",".join("?" * len(need))
            for r in self.conn.execute(
                    f"SELECT scan_id, obs_id, cls_raw, cutter_raw FROM observations"
                    f" WHERE scan_id IN ({ph})", need):
                obs_of.setdefault(int(r["scan_id"]), []).append(
                    (int(r["obs_id"]), r["cls_raw"], r["cutter_raw"]))
            acts = self.conn.execute(
                f"SELECT scan_id, action_id, obs_id, type, revokes FROM actions"
                f" WHERE scan_id IN ({ph})"
                # 必须显式排序：下面按「后写覆盖先写」取最近一条处置，
                # 依赖返回顺序的话，查询计划一换（走 idx_actions_obs 而不是
                # idx_actions_scan）就会把"最近一条"判成"最早一条"，
                # 表现是改过号的书又变回"读不全"。别再省这两个字。
                " ORDER BY action_id", need).fetchall()
            revoked = {int(r["revokes"]) for r in acts
                       if r["type"] == "revoke" and r["revokes"] is not None}
            for r in acts:
                if r["type"] == "revoke" or int(r["action_id"]) in revoked:
                    continue
                sid = int(r["scan_id"])
                if r["obs_id"] is None:
                    if r["type"] == "confirm":
                        confirmed.add(sid)
                    elif r["type"] == "empty":
                        emptied.add(sid)
                else:
                    types_of.setdefault(sid, {})[int(r["obs_id"])] = str(r["type"])

        # 判过"处理完"的处置。unreadable 仍然算没处理完 —— 人只是标了"看不清"，
        # 这本书到底在哪还没结论，所以它进 n_pending 而不是 n_done。
        finished = {"confirm", "correct", "wrong_shelf", "reshelved"}

        out = []
        for cid in order:
            code, col, row = base[cid]
            p = picked.get(cid)
            sid = p[0] if p else None
            n_readings = n_books = n_done = n_pending = n_unreadable = 0
            if sid:
                obs = obs_of.get(sid, [])
                types = types_of.get(sid, {})
                n_readings = len(obs)
                n_books = sum(1 for _, cls, _c in obs if cls)
                for oid, cls, cutter in obs:
                    # 碎片（读到了文字但拼不出索书号）**既不是"已处理"也不是"待处理的书"**。
                    # 把它们算进 pending，界面就会显示"57 本待处理"，而这一格其实只有 32 本 ——
                    # 这正是 HANDOFF 里那条"读数 ≠ 本数"的坑。
                    if not cls:
                        continue
                    t = types.get(oid)
                    if t == "unreadable":
                        n_unreadable += 1
                    elif t in finished:
                        n_done += 1
                    elif cutter:
                        n_done += 1        # 读全了、没人动 → 默认对
                    else:
                        n_pending += 1     # 读不全、没人动 → 这才是要看的
            out.append(CellSnapshot(
                cell_id=cid, code=code, col_no=col, row_no=row,
                scan_id=sid, scan_status=(p[1] if p else None),
                captured_at=(p[2] if p else None),
                capture_count=len(shots[cid]),
                n_readings=n_readings, n_books=n_books, n_done=n_done,
                n_pending=n_pending, n_unreadable=n_unreadable,
                cell_confirmed=(sid in confirmed) if sid else False,
                # 空架结论有两种落法：挂在拍摄上（读出来 0 本）、或压根没拍。
                # 后者只在这一格**没有 done 拍摄**时算数 —— 后来真读出了书，
                # 旧结论自动作废（记录留着可审计，但不覆盖真实读数）。
                cell_empty=(sid in emptied) or (cid in empty_cells and not has_done[cid])))
        return tuple(out)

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

    def reclaim_all_running(self) -> int:
        """把全部 running 拍回 queued。**只在进程启动时调**（见 port 里的说明）。

        现场最典型的场景：拍到一半关了窗口 / 笔记本没电，重启之后那条
        一直显示"识别中"，等 10 分钟才动 —— 人会以为坏了，反复重拍，
        又制造出一堆 superseded。
        """
        cur = self.conn.execute(
            "UPDATE scans SET status='queued', locked_at=NULL WHERE status='running'")
        self.conn.commit()
        return cur.rowcount or 0

    def queue_depth(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM scans WHERE status='queued'").fetchone()[0])

    # ── 人工处置 ──

    def add_action(self, action: Action) -> int:
        cur = self.conn.execute(
            "INSERT INTO actions(scan_id, cell_id, round_id, obs_id, type,"
            " corrected_call_no, operator, at, note, revokes)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (action.scan_id, action.cell_id, action.round_id, action.obs_id,
             action.type.value, action.corrected_call_no, action.operator,
             action.at, action.note, action.revokes))
        self.conn.commit()
        return int(cur.lastrowid)

    def get_action(self, action_id: int) -> Optional[Action]:
        row = self.conn.execute(
            "SELECT * FROM actions WHERE action_id=?", (action_id,)).fetchone()
        return self._to_action(row) if row else None

    def actions_of_cell(self, cell_id: int,
                        round_id: Optional[int] = None) -> Tuple[Action, ...]:
        """这一格的全部处置，**包括没拍就下的那条整格结论**（scan_id 为空）。

        为什么需要它：`actions_of_scan` 按 scan_id 查，扫不到的"空架"结论就丢了，
        界面于是永远显示"没拍过"，人能点一次、点不了第二次（撤销不了）。

        传 round_id 时按轮过滤：没拍的结论只能靠 round_id 认（它没有 scan），
        不过滤的话上一轮标的空架会串到这一轮。
        """
        if round_id is None:
            rows = self.conn.execute(
                "SELECT * FROM actions WHERE cell_id=? OR scan_id IN"
                " (SELECT scan_id FROM scans WHERE cell_id=?) ORDER BY action_id",
                (cell_id, cell_id))
        else:
            rows = self.conn.execute(
                "SELECT * FROM actions"
                " WHERE (scan_id IS NULL AND cell_id=? AND round_id=?)"
                "    OR scan_id IN (SELECT scan_id FROM scans"
                "                   WHERE cell_id=? AND round_id=?)"
                " ORDER BY action_id", (cell_id, round_id, cell_id, round_id))
        return tuple(self._to_action(r) for r in rows)

    def actions_of_scan(self, scan_id: int) -> Tuple[Action, ...]:
        rows = self.conn.execute(
            "SELECT * FROM actions WHERE scan_id=? ORDER BY action_id", (scan_id,))
        return tuple(self._to_action(r) for r in rows)

    @staticmethod
    def _to_action(r: sqlite3.Row) -> Action:
        keys = r.keys()
        return Action(
            action_id=int(r["action_id"]),
            scan_id=(int(r["scan_id"]) if r["scan_id"] is not None else None),
            cell_id=(int(r["cell_id"]) if r["cell_id"] is not None else None),
            round_id=(int(r["round_id"]) if "round_id" in keys
                      and r["round_id"] is not None else None),
            obs_id=r["obs_id"], type=ActionType(r["type"]),
            corrected_call_no=r["corrected_call_no"], operator=r["operator"],
            at=str(r["at"]), note=r["note"], revokes=r["revokes"])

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

    def cell_conclusion(self, round_id: int, cell_id: int) -> Optional[str]:
        """这一格在本轮有没有**还算数**的整格结论（confirm / empty，未被撤销）。

        ★ 口径必须和 `reviewed_scan_ids` 一致：**只认当前 done 那条拍摄上的结论**。
        重拍之后旧 scan 变 `superseded`，挂在它上面的「看完了」就不再代表这一格了
        —— 界面已经回到"待处理"（`reviewed_scan_ids` 只查当前 scan），
        这里要是还认旧结论，就会出现"界面说没看完、改格却说有结论"的两套口径
        （2026-11-05 实测踩到：改格被误拦）。

        没拍就置空的结论（`scan_id` 为空）走 `cell_id + round_id`，照样认。
        """
        row = self.conn.execute(
            """
            SELECT a.type FROM actions a
             WHERE a.obs_id IS NULL
               AND a.type IN ('confirm','empty')
               AND (
                 (a.scan_id IS NOT NULL AND EXISTS (
                    SELECT 1 FROM scans s
                     WHERE s.scan_id=a.scan_id AND s.status='done'
                       AND s.round_id=? AND s.cell_id=?))
                 OR (a.scan_id IS NULL AND a.round_id=? AND a.cell_id=?)
               )
               AND NOT EXISTS (SELECT 1 FROM actions r
                                WHERE r.type='revoke' AND r.revokes=a.action_id)
             ORDER BY a.action_id DESC LIMIT 1
            """, (round_id, cell_id, round_id, cell_id)).fetchone()
        return str(row["type"]) if row else None

    def rebind_cell(self, scan_id: int, cell_id: int) -> None:
        """把一条拍摄改绑到另一格。**只改 `scans.cell_id`**。

        读数只挂 scan、处置只挂 obs/scan，所以它们自动跟着走 —— 这是对的：
        书确实被读到过、号确实被人改过，换个格不改变这两件事。
        """
        try:
            self.conn.execute("UPDATE scans SET cell_id=? WHERE scan_id=?",
                              (int(cell_id), int(scan_id)))
            self.conn.commit()
        except sqlite3.IntegrityError as e:
            # 部分唯一索引：同一轮同一格只能有一条 done。service 会先查一遍，
            # 走到这里说明两个请求同时改到同一格 —— 翻成人话，别抛英文 SQL。
            if "UNIQUE" in str(e).upper():
                raise InvalidInputError(
                    "那一格已经有一条识别完的拍摄了；同一格只能留一条，"
                    "要换请先重拍那一格") from e
            raise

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
            manual_cell_id=(row["manual_cell_id"] if "manual_cell_id" in keys else None),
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
