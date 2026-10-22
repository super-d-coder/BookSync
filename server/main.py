# -*- coding: utf-8 -*-
"""BookSync 服务端（FastAPI + SQLite）。契约 =《前后端接口文档 v2》。

启动：
    .venv/bin/python -m uvicorn server.main:app --host 0.0.0.0 --port 8000
初始化：
    .venv/bin/python server/seed.py

要点：
- 检验打回不是 HTTP 错误：200 + status=rejected（前端拿 reason 做引导）
- 打回原因分三种报（多码/码太小/没码），允许同时多条
- verdict 红线：拿不准一律 suspect，绝不猜成 misplaced（judge.py）
- 人工结论只追加 actions，不改 items；撤销 = 追加 revoke
- 「本格当前结果」是视图：同 cell_id 最新一条 status∈{ok,partial}
"""
import io
import json
import re
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reader2 import overlay  # noqa: E402
from reader2.rules import SORT_RULE, norm_callno  # noqa: E402
from server import engine_adapter as engine  # noqa: E402
from server import judge  # noqa: E402
from server.db import STORAGE_DIR, connect, init_db  # noqa: E402

MIN_BARCODE_PX = 200
MAX_QUEUE = 5

app = FastAPI(title="BookSync", version="0.1")

_db_lock = threading.Lock()
_conn = None
_busy = 0


def db():
    global _conn
    if _conn is None:
        _conn = connect()
        _conn.execute("PRAGMA busy_timeout=5000")
        init_db(_conn)
    return _conn


def err(status, code, message, detail=None):
    return JSONResponse(status_code=status,
                        content={"error": {"code": code, "message": message,
                                           "detail": detail}})


def now():
    return datetime.now().isoformat(timespec="seconds").replace("T", " ")


@app.on_event("startup")
def _startup():
    db()
    engine.prewarm()


# ── 轮次 ─────────────────────────────────────────────────────

@app.get("/api/v1/rounds")
def list_rounds():
    rows = db().execute("SELECT * FROM rounds ORDER BY started_at").fetchall()
    return {"rounds": [dict(r) for r in rows]}


@app.post("/api/v1/rounds")
def create_round(payload: dict = None):
    payload = payload or {}
    rid = "r_" + uuid.uuid4().hex[:6]
    with _db_lock:
        db().execute("INSERT INTO rounds(round_id,name,status,started_at) VALUES(?,?,'open',?)",
                     (rid, payload.get("name") or "巡查", now()))
        db().commit()
    return {"round_id": rid}


def current_round():
    r = db().execute("SELECT round_id FROM rounds WHERE status='open'"
                     " ORDER BY started_at DESC LIMIT 1").fetchone()
    return r["round_id"] if r else None


# ── 上传（唯一写入口）────────────────────────────────────────

@app.post("/api/v1/captures")
def post_capture(image: UploadFile = File(...),
                 round_id: Optional[str] = Form(None),
                 operator: Optional[str] = Form(None),
                 cell_id: Optional[str] = Form(None),
                 force: Optional[str] = Form(None)):
    global _busy
    if _busy > MAX_QUEUE:
        return err(503, "ENGINE_BUSY", "识别队列已满，稍后再试")
    _busy += 1
    try:
        return _handle_capture(image, round_id, operator, cell_id,
                               force in ("1", "true", "True"))
    finally:
        _busy -= 1


def _handle_capture(image, round_id, operator, manual_cell, force):
    raw = image.file.read()
    if not raw:
        return err(400, "BAD_IMAGE", "空文件")
    cid = "c_" + uuid.uuid4().hex[:8]
    cap_dir = STORAGE_DIR / cid
    cap_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(image.filename or "x.jpg").suffix.lower() or ".jpg"
    raw_path = cap_dir / f"raw{suffix}"
    raw_path.write_bytes(raw)

    try:
        pil = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        return err(400, "BAD_IMAGE", "无法解码的图片")
    thumb = pil.copy()
    thumb.thumbnail((640, 640))
    thumb.save(cap_dir / "thumb.jpg", quality=80)

    # ── 检验（判据 1：恰好 1 个格位码；判据 2：码宽 >= 200px）──
    img_cv = engine.load_image(raw_path)
    barcodes = engine.inspect_barcodes(img_cv) if img_cv is not None else None
    reject, degrade = [], []
    decoded_cell, barcode_px = None, None
    if barcodes is None:
        degrade.append("本机无条码解码库，检验跳过")
    else:
        cells = [b for b in barcodes if engine.CELL_CODE_RE.match(b["text"])]
        if len(cells) == 0:
            reject.append("没拍到条码：请往下挪，把本格下方层板的条码拍进来")
        elif len(cells) > 1:
            reject.append("框跨了两格：画面里有 %d 个格位码，请重新框住一格"
                          % len(cells))
        else:
            decoded_cell = cells[0]["text"]
            barcode_px = int(cells[0]["width"])
        widths = [b["width"] for b in cells] or [None]
        if cells and max(w for w in widths if w) < MIN_BARCODE_PX:
            reject.append("条码太小（%dpx < %dpx）：离得太远或图被压缩，请走近重拍"
                          % (max(widths), MIN_BARCODE_PX))
            if not decoded_cell and len(cells) == 1:
                decoded_cell = cells[0]["text"]

    if reject and not force:
        with _db_lock:
            db().execute(
                "INSERT INTO captures(capture_id,round_id,cell_id,cell_source,status,"
                "reject_reason,image_path,thumb_path,operator,created_at)"
                " VALUES(?,?,?,?,'rejected',?,?,?,?,?)",
                (cid, round_id or current_round(), manual_cell,
                 "manual" if manual_cell else "none",
                 json.dumps(reject, ensure_ascii=False), str(raw_path),
                 str(cap_dir / "thumb.jpg"), operator, now()))
            db().commit()
        return {"capture_id": cid, "status": "rejected",
                "reject_reason": reject, "degrade_reasons": [],
                "cell_id": manual_cell, "cell_source": "manual" if manual_cell else "none",
                "items": []}
    if reject and force:
        degrade += ["强制继续：" + r for r in reject]

    # cell_id 冲突规则（冻结）：码解出则码为准；force 且与手输不一致 → 整格 suspect
    cell_conflict = bool(decoded_cell and manual_cell and decoded_cell != manual_cell)
    if decoded_cell:
        cell, cell_source = decoded_cell, "barcode"
    elif manual_cell:
        cell, cell_source = manual_cell, "manual"
        degrade.append("码为手输")
    else:
        cell, cell_source = None, "none"

    # ── 引擎 ──
    try:
        result = engine.run(raw_path, img=img_cv)
    except SystemExit as e:
        with _db_lock:
            db().execute(
                "INSERT INTO captures(capture_id,round_id,cell_id,cell_source,status,"
                "reject_reason,image_path,operator,created_at) VALUES(?,?,?,?,'failed',?,?,?,?)",
                (cid, round_id or current_round(), cell, cell_source, str(e),
                 str(raw_path), operator, now()))
            db().commit()
        return {"capture_id": cid, "status": "failed", "reject_reason": [str(e)],
                "cell_id": cell, "cell_source": cell_source, "items": []}

    records = result.get("records") or []
    # 引擎模式如果没有独立解码，用引擎读到的格位码兜底
    if cell is None and result.get("cell_codes"):
        cs = [c for c in result["cell_codes"] if engine.CELL_CODE_RE.match(c)]
        if cs:
            cell, cell_source = cs[-1], "barcode"

    # ── 判定 ──
    verdicts = judge.judge(db(), cell, records)
    if cell_conflict:
        for i, v in enumerate(verdicts):
            if v["verdict"] == "ok":
                v["verdict"] = "suspect"
                v["reason"] = "格位码与手输不一致（码为准 %s / 手输 %s）" % (decoded_cell, manual_cell)
        degrade.append("格位码与手输不一致")

    status = "partial" if degrade else "ok"
    norm_scale = round(280.0 / barcode_px, 3) if barcode_px else None
    est_books = len(records)
    est_missing = 0

    # ── 入库 ──
    bands = result.get("bands") or {}
    label = bands.get("label") or (None, None)
    spine = bands.get("spine") or (None, None)
    with _db_lock:
        db().execute(
            "INSERT INTO captures(capture_id,round_id,cell_id,cell_source,status,"
            "reject_reason,degrade_reasons,image_path,thumb_path,overlay_path,"
            "norm_scale,barcode_px,est_books,est_missing,result_json,engine_ver,"
            "elapsed_ms,operator,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, round_id or current_round(), cell, cell_source, status,
             None, json.dumps(degrade, ensure_ascii=False), str(raw_path),
             str(cap_dir / "thumb.jpg"), str(cap_dir / "overlay.jpg"),
             norm_scale, barcode_px, est_books, est_missing,
             json.dumps(result, ensure_ascii=False, default=str),
             result.get("engine_ver"), result.get("elapsed_ms"), operator, now()))

        order = sorted(range(len(records)), key=lambda i: records[i].get("x") or 0)
        seq_of = {idx: s + 1 for s, idx in enumerate(order)}
        item_ids = [None] * len(records)
        for i, r in enumerate(records):
            v = verdicts[i]
            cur = db().execute(
                "INSERT INTO items(capture_id,cell_id,x,seq,call_no,cls,cutter,complete,"
                "cls_score,cutter_score,title_text,flags,barcode,verdict,reason,"
                "target_side,target_cell) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, cell, r.get("x"), seq_of[i], r.get("call_no"), r.get("cls"),
                 r.get("cutter"), 1 if r.get("complete") else 0,
                 r.get("cls_score"), r.get("cutter_score"), r.get("title_text"),
                 json.dumps(r.get("flags") or [], ensure_ascii=False),
                 _catalog_barcode(r), v["verdict"], v["reason"],
                 v["target_side"], v["target_cell"]))
            item_ids[i] = cur.lastrowid
        db().commit()

    # ── 产出：中文标记图 + 证据图 ──
    recs_view = [dict(r, seq=seq_of[i]) for i, r in enumerate(records)]
    try:
        ov = overlay.render(pil, recs_view, verdicts, cell, now(),
                            spine_top=spine[0], label_bottom=label[1])
        ov.save(cap_dir / "overlay.jpg", quality=86)
    except Exception as e:
        print("overlay 生成失败：", e)
    crops_dir = cap_dir / "crops"
    crops_dir.mkdir(exist_ok=True)
    ev_paths = {}
    for i in range(len(records)):
        c = overlay.crop_item(pil, recs_view, i,
                              spine_top=spine[0], label_bottom=label[1])
        if c is not None:
            p = crops_dir / f"{item_ids[i]}.jpg"
            c.save(p, quality=86)
            ev_paths[i] = str(p)
    with _db_lock:
        for i, p in ev_paths.items():
            db().execute("UPDATE items SET evidence_path=? WHERE item_id=?",
                         (p, item_ids[i]))
        db().commit()

    return _capture_payload(cid)


def _catalog_barcode(r):
    """用 call_no（规范化后）反查 catalog；恰好 1 条才回填，否则 NULL。"""
    if not r.get("call_no"):
        return None
    rows = db().execute("SELECT barcode FROM catalog WHERE call_no=? LIMIT 2",
                        (norm_callno(r["call_no"]),)).fetchall()
    return rows[0]["barcode"] if len(rows) == 1 else None


def _item_dict(row):
    d = dict(row)
    d["flags"] = json.loads(d.get("flags") or "[]")
    d["complete"] = bool(d["complete"])
    d["evidence_url"] = (f"/storage/{d['capture_id']}/crops/{d['item_id']}.jpg"
                         if d.get("evidence_path") else None)
    d.pop("evidence_path", None)
    rev = db().execute(
        "SELECT a.result FROM actions a WHERE a.item_id=? AND a.type='review'"
        " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
        " ORDER BY a.id DESC LIMIT 1", (d["item_id"],)).fetchone()
    d["review"] = rev["result"] if rev else None
    return d


def _capture_payload(cid):
    cap = db().execute("SELECT * FROM captures WHERE capture_id=?", (cid,)).fetchone()
    if not cap:
        return None
    items = [_item_dict(r) for r in db().execute(
        "SELECT * FROM items WHERE capture_id=? ORDER BY seq", (cid,))]
    summary = {"total": len(items),
               "ok": sum(1 for i in items if i["verdict"] == "ok"),
               "misplaced": sum(1 for i in items if i["verdict"] == "misplaced"),
               "suspect": sum(1 for i in items if i["verdict"] == "suspect")}
    return {
        "capture_id": cid,
        "status": cap["status"],
        "reject_reason": json.loads(cap["reject_reason"]) if cap["reject_reason"] else None,
        "degrade_reasons": json.loads(cap["degrade_reasons"] or "[]"),
        "cell_id": cap["cell_id"],
        "cell_source": cap["cell_source"],
        "est_books": cap["est_books"],
        "est_missing": cap["est_missing"],
        "summary": summary,
        "overlay_url": f"/storage/{cid}/overlay.jpg" if cap["overlay_path"] else None,
        "engine": {"version": cap["engine_ver"], "elapsed_ms": cap["elapsed_ms"],
                   "sort_rule": SORT_RULE},
        "norm_scale": cap["norm_scale"], "barcode_px": cap["barcode_px"],
        "items": items,
    }


@app.get("/api/v1/captures/{cid}")
def get_capture(cid: str):
    p = _capture_payload(cid)
    return p if p else err(404, "NOT_FOUND", f"capture {cid} 不存在")


# ── 条目与动作 ───────────────────────────────────────────────

OPEN_SQL = (" AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.item_id=items.item_id"
            " AND a.type IN ('review','reshelve')"
            " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id))")

# 「当前结果」口径：同 cell_id 最新一条 status∈{ok,partial}（按 rowid，created_at 同秒会并列）。
# /items 与 /stats 只统计各格当前 capture 的条目 —— 否则重拍会把旧条目重复计入。
CURRENT_SQL = (" AND c.rowid = (SELECT MAX(c2.rowid) FROM captures c2"
               " WHERE c2.cell_id = c.cell_id AND c2.status IN ('ok','partial'))")


@app.get("/api/v1/items")
def list_items(verdict: Optional[str] = None, open: Optional[int] = None,
               sort: str = "target", q: Optional[str] = None,
               page: int = 1, page_size: int = 50):
    sql = ("SELECT items.* FROM items JOIN captures c ON c.capture_id=items.capture_id"
           " WHERE c.status IN ('ok','partial')" + CURRENT_SQL)
    args = []
    if verdict:
        sql += " AND items.verdict=?"
        args.append(verdict)
    if open:
        sql += OPEN_SQL
    if q:
        sql += " AND (items.title_text LIKE ? OR items.call_no LIKE ?)"
        args += [f"%{q}%", f"{q}%"]
    total = db().execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
    if sort == "found_at":
        sql += " ORDER BY c.created_at DESC, items.seq"
    else:
        sql += " ORDER BY COALESCE(items.target_side,''), COALESCE(items.target_cell,''), items.cell_id, items.seq"
    sql += " LIMIT ? OFFSET ?"
    args += [page_size, (page - 1) * page_size]
    rows = db().execute(sql, args).fetchall()
    return {"total": total, "page": page, "page_size": page_size,
            "items": [_item_dict(r) for r in rows]}


@app.post("/api/v1/items/{item_id}/actions")
def post_action(item_id: int, payload: dict):
    it = db().execute("SELECT item_id FROM items WHERE item_id=?", (item_id,)).fetchone()
    if not it:
        return err(404, "NOT_FOUND", f"item {item_id} 不存在")
    typ = payload.get("type")
    if typ not in ("review", "reshelve", "revoke"):
        return err(400, "BAD_IMAGE", "type 必须是 review|reshelve|revoke")
    result = payload.get("result")
    if typ == "review" and result not in ("ok", "wrong", "unreadable"):
        return err(400, "BAD_IMAGE", "review 的 result 必须是 ok|wrong|unreadable")
    if typ == "reshelve":
        result = "done"
    revokes = payload.get("revokes")
    if typ == "revoke" and not revokes:
        return err(400, "BAD_IMAGE", "revoke 必须带 revokes（被撤销的 action id）")
    with _db_lock:
        cur = db().execute(
            "INSERT INTO actions(item_id,type,result,revokes,corrected_call_no,operator,at,note)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (item_id, typ, result, revokes, payload.get("corrected_call_no"),
             payload.get("operator"), now(), payload.get("note")))
        db().commit()
    return {"action_id": cur.lastrowid, "item_id": item_id, "type": typ, "result": result}


# ── 单格当前结果 / 汇总 ──────────────────────────────────────

@app.get("/api/v1/cells/{cell_id}")
def get_cell(cell_id: str, current: int = 1):
    cap = db().execute(
        "SELECT capture_id FROM captures WHERE cell_id=? AND status IN ('ok','partial')"
        " ORDER BY rowid DESC LIMIT 1", (cell_id,)).fetchone()
    if not cap:
        return err(404, "NOT_FOUND", f"格 {cell_id} 还没有有效拍摄")
    return _capture_payload(cap["capture_id"])


@app.get("/api/v1/stats")
def stats(round_id: Optional[str] = None):
    cond, args = "", []
    if round_id:
        cond, args = " AND round_id=?", [round_id]
    total_cells = db().execute("SELECT COUNT(*) FROM cells WHERE active=1").fetchone()[0]
    scanned = db().execute(
        f"SELECT COUNT(DISTINCT cell_id) FROM captures WHERE status IN ('ok','partial')"
        f" AND cell_id IS NOT NULL{cond}", args).fetchone()[0]

    def count_open(verdict):
        return db().execute(
            "SELECT COUNT(*) FROM items JOIN captures c ON c.capture_id=items.capture_id"
            " WHERE items.verdict=? AND c.status IN ('ok','partial')"
            + CURRENT_SQL + OPEN_SQL,
            (verdict,)).fetchone()[0]

    misplaced_open = count_open("misplaced")
    suspect_open = count_open("suspect")
    sides = [dict(r) for r in db().execute(
        "SELECT side, COUNT(*) AS cells,"
        " SUM(CASE WHEN cell_id IN (SELECT DISTINCT cell_id FROM captures"
        "   WHERE status IN ('ok','partial')) THEN 1 ELSE 0 END) AS scanned"
        " FROM cells WHERE active=1 GROUP BY side")]
    return {"scanned_cells": scanned, "total_cells": total_cells,
            "coverage": round(scanned / total_cells, 3) if total_cells else 0,
            "misplaced_open": misplaced_open, "suspect_open": suspect_open,
            "sides": sides, "scanned_vs_total": f"{scanned}/{total_cells}"}


# ── 静态资源 ─────────────────────────────────────────────────

STORAGE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/storage", StaticFiles(directory=STORAGE_DIR), name="storage")
WEB_DIR = ROOT / "web"
if WEB_DIR.exists():
    app.mount("/app", StaticFiles(directory=WEB_DIR, html=True), name="web")


@app.get("/")
def index():
    return RedirectResponse("/app/m.html")
