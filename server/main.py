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
from reader2.rules import SORT_RULE, norm_callno, sort_key  # noqa: E402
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
        # 条码是「每册唯一」的：同一次拍摄里若两本被反查到同一个条码，说明书目库
        # 复本数不足或索书号重复 —— 一律留空，宁可没有也不能给错（2026-10-25 修）。
        bar_of = [_catalog_barcode(r) for r in records]
        dup = {}
        for i, b in enumerate(bar_of):
            if b:
                dup.setdefault(b, []).append(i)
        for b, idxs in dup.items():
            if len(idxs) > 1:
                for i in idxs:
                    bar_of[i] = None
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
                 bar_of[i], v["verdict"], v["reason"],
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
        "SELECT a.result, a.at, a.corrected_call_no FROM actions a"
        " WHERE a.item_id=? AND a.type='review'"
        " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
        " ORDER BY a.id DESC LIMIT 1", (d["item_id"],)).fetchone()
    d["review"] = rev["result"] if rev else None
    d["review_at"] = rev["at"] if rev else None
    d["corrected_call_no"] = rev["corrected_call_no"] if rev else None
    sh = db().execute(
        "SELECT a.at FROM actions a WHERE a.item_id=? AND a.type='reshelve'"
        " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
        " ORDER BY a.id DESC LIMIT 1", (d["item_id"],)).fetchone()
    d["reshelved"] = sh["at"] if sh else None
    # 展示用的「最终索书号」：人工改过就以人工为准，原始读数仍留在 call_no 里
    d["call_no_final"] = d["corrected_call_no"] or d.get("call_no")
    d["title_final"] = d.get("corrected_title") or d.get("title_text")
    d["hint"] = _hint_of(d)
    d["state"] = _state_of(d)
    # 标红/修正时给出「应归哪一格」——调真值库（catalog）与格区间两路
    if d["state"] in ("misplaced", "archived_fixed"):
        d["suggest"] = _resolve_cell(d["call_no_final"])
    else:
        d["suggest"] = None
    return d


def _state_of(it):
    """一本书在流程里的状态。`verdict` 是引擎结论（不可变），这里叠人工处置。

    auto_ok  引擎判为正常且没人动过 → **自动归档，不需要人复核**
    ok       人工确认无误 → 归档
    fixed    人工改了索书号（书确实在本格）→ 归档
    misplaced 人工判为错架 → 红，等归位
    unreadable 人工标读不出 → 仍待处理
    reshelved 已归位（错架处置完成）
    """
    if it.get("reshelved"):
        return "reshelved"
    r = it.get("review")
    if r:
        return {"ok": "ok", "fixed": "archived_fixed",
                "misplaced": "misplaced", "unreadable": "unreadable",
                "wrong": "misplaced"}.get(r, r)      # wrong 是旧值，按错架处理
    return "auto_ok" if it.get("verdict") == "ok" else "suspect"


ARCHIVED_STATES = {"auto_ok", "ok", "archived_fixed"}

# 判定理由 → 「人该怎么看」的一句话。理由由 judge 生成（说人话，不带旗标名），
# 这里只按关键词映射建议，避免把建议塞进数据库（改了不用重扫）。
_HINTS = [
    ("缺种次号", "对照证据图看书标最下面一行：把「/」后面那一截（如 D582）读出来"),
    ("两种读法", "点缩略图放大，看两个候选里哪个对；都认不出就点 ✎ 按书标直接改"),
    ("首字母是系统猜的", "看书标上以字母开头的那一段，确认首字母到底是哪个"),
    ("顺序反了", "和相邻那本比一比：这一对里有一本放错了位置"),
    ("不属于本格", "大概率放错了格：点 ✘ 标错架，系统会算出它该在哪"),
    ("整格都像", "整格都像别的格的书：先确认格位码（层板上的条码）有没有读错"),
    ("接不上左边那一格", "本格第一本放错了，或左边那格最后少了一本"),
    ("区间不能用来判断", "这一格的馆方区间值本身可疑，只能靠人工看"),
    ("空位", "这一格在馆方表里是空位：实物有书说明台账该更新了"),
]


def _hint_of(d):
    text = d.get("reason") or ""
    out = [h for kw, h in _HINTS if kw in text]
    return "；".join(out[:2]) or None


def _resolve_cell(call_no):
    """给一个索书号，回答「它应该在哪一格」。三路来源，冲突时都返回。

    by_range  区间严格包含它 → 最可信
    by_chain  不在任何区间、但落在两格之间的「缝隙」→ 按蛇形顺序应归**下一格的开头**
              （馆方表只记观测端点，端点之间本来就会有缝；实测 J80/R571 就是这种情况）
    by_catalog 真值库/馆方库给的架位号（临时库是「记录在哪格」，不是「应归哪格」）
    """
    if not call_no:
        return {"call_no": None, "by_range": None, "by_chain": None,
                "by_catalog": None, "by_range_ambiguous": False}
    key = norm_callno(call_no)
    k = sort_key(key)
    rows = db().execute(
        "SELECT cell_id, from_no, to_no FROM cell_ranges WHERE scope='cell'"
        " AND from_no IS NOT NULL AND to_no IS NOT NULL"
        " AND cell_id NOT IN (SELECT cell_id FROM cell_ranges_anomaly)").fetchall()
    hits = [r["cell_id"] for r in rows
            if sort_key(r["from_no"]) <= k <= sort_key(r["to_no"])]
    by_range = hits[0] if len(hits) == 1 else None

    def chain(cid):
        try:
            _s, row, lay = cid.split("-")
            return (int(row), int(lay))
        except ValueError:
            return (999, 999)

    by_chain = None
    if not hits:
        nxt = sorted((r for r in rows if sort_key(r["from_no"]) > k), key=lambda r: chain(r["cell_id"]))
        by_chain = nxt[0]["cell_id"] if nxt else None

    cats = db().execute(
        "SELECT DISTINCT shelf_cell FROM catalog WHERE call_no=? AND shelf_cell IS NOT NULL",
        (key,)).fetchall()
    return {"call_no": call_no,
            "by_range": by_range,
            "by_chain": by_chain,
            "by_range_ambiguous": len(hits) > 1,
            "by_catalog": cats[0]["shelf_cell"] if len(cats) == 1 else None}


def _catalog_index(call_nos):
    """一次查出这批索书号在 catalog 里的命中：{norm_callno: [{barcode,title,call_no}...]}。

    复本会有多条（同一索书号 2 本），所以不能只取 1 条 —— 能否回填 items.barcode
    仍由 `_catalog_barcode()` 按「恰好 1 条」的规则决定，这里只做展示用命中。
    """
    keys = sorted({norm_callno(c) for c in call_nos if c})
    if not keys:
        return {}
    q = ",".join("?" * len(keys))
    rows = db().execute(
        f"SELECT barcode, title, call_no FROM catalog WHERE call_no IN ({q})", keys)
    out = {}
    for r in rows:
        out.setdefault(r["call_no"], []).append(
            {"barcode": r["barcode"], "title": r["title"], "call_no": r["call_no"]})
    return out


def _summarize_items(items):
    """按「流程状态」汇总，而不是按引擎判定 —— 绿=已归档，黄=待人看，红=错架。

    ok / suspect 两个旧键保留，表示**引擎原始判定**分布，方便对比。
    """
    s = {"total": len(items), "archived": 0, "todo": 0, "misplaced": 0,
         "reshelved": 0, "fixed": 0, "catalog_hit": 0, "ok": 0, "suspect": 0}
    for i in items:
        st = i.get("state")
        if st in ARCHIVED_STATES:
            s["archived"] += 1
            if st == "archived_fixed":
                s["fixed"] += 1
        elif st == "reshelved":
            s["reshelved"] += 1
        elif st == "misplaced":
            s["misplaced"] += 1
        else:
            s["todo"] += 1
        if i.get("catalog"):
            s["catalog_hit"] += 1
        if i.get("verdict") == "ok":
            s["ok"] += 1
        elif i.get("verdict") == "suspect":
            s["suspect"] += 1
    return s


def _capture_payload(cid):
    cap = db().execute("SELECT * FROM captures WHERE capture_id=?", (cid,)).fetchone()
    if not cap:
        return None
    items = [_item_dict(r) for r in db().execute(
        "SELECT * FROM items WHERE capture_id=? ORDER BY seq", (cid,))]
    idx = _catalog_index([i["call_no"] for i in items])
    for i in items:
        i["catalog"] = idx.get(norm_callno(i["call_no"]), []) if i["call_no"] else []
    summary = _summarize_items(items)
    return {
        "capture_id": cid,
        "status": cap["status"],
        "created_at": cap["created_at"],
        "round_id": cap["round_id"],
        "operator": cap["operator"],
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


@app.get("/api/v1/captures")
def list_captures(cell_id: Optional[str] = None, round_id: Optional[str] = None,
                  include_rejected: int = 0, limit: int = 50, offset: int = 0):
    """拍摄记录（倒序）—— 前端「回看」的入口。

    新增于 2026-10-25：此前只有 `GET /captures/{cid}` 单查，前端无法列出"都拍过什么"，
    导致退出页面后再也看不到那次识别结果（详见 docs/前端交互问题分析-20261025.md）。
    """
    cond, args = " WHERE 1=1", []
    if cell_id:
        cond += " AND c.cell_id=?"
        args.append(cell_id)
    if round_id:
        cond += " AND c.round_id=?"
        args.append(round_id)
    if not include_rejected:
        cond += " AND c.status!='rejected'"
    total = db().execute(f"SELECT COUNT(*) FROM captures c{cond}", args).fetchone()[0]
    rows = db().execute(
        "SELECT c.capture_id, c.cell_id, c.cell_source, c.status, c.created_at,"
        " c.engine_ver, c.elapsed_ms, c.barcode_px, c.overlay_path, c.thumb_path"
        f" FROM captures c{cond} ORDER BY c.rowid DESC LIMIT ? OFFSET ?",
        args + [limit, offset]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d.update(_capture_counts(d["capture_id"]))
        d["overlay_url"] = (f"/storage/{d['capture_id']}/overlay.jpg"
                            if d["overlay_path"] else None)
        d["thumb_url"] = (f"/storage/{d['capture_id']}/thumb.jpg"
                          if d["thumb_path"] else None)
        d.pop("overlay_path", None)
        d.pop("thumb_path", None)
        d["detail_url"] = f"/app/c.html?capture={d['capture_id']}"
        out.append(d)
    return {"total": total, "limit": limit, "offset": offset, "captures": out}


def _capture_counts(cid):
    """一次拍摄的流程进度：归档 / 待处理 / 错架 / 已归位。"""
    rows = db().execute(
        "SELECT verdict,"
        " (SELECT a.result FROM actions a WHERE a.item_id=items.item_id AND a.type='review'"
        "   AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
        "   ORDER BY a.id DESC LIMIT 1) AS review,"
        " (SELECT 1 FROM actions a WHERE a.item_id=items.item_id AND a.type='reshelve'"
        "   AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
        "   LIMIT 1) AS shelf"
        " FROM items WHERE capture_id=?", (cid,)).fetchall()
    c = {"n": len(rows), "archived": 0, "todo": 0, "misplaced": 0, "reshelved": 0,
         "ok": 0, "suspect": 0}
    for r in rows:
        st = _state_of({"verdict": r["verdict"], "review": r["review"],
                        "reshelved": r["shelf"]})
        if st in ARCHIVED_STATES:
            c["archived"] += 1
        elif st == "reshelved":
            c["reshelved"] += 1
        elif st == "misplaced":
            c["misplaced"] += 1
        else:
            c["todo"] += 1
        c["ok" if r["verdict"] == "ok" else "suspect"] += 1
    return c


@app.get("/api/v1/actions")
def list_actions(capture_id: Optional[str] = None, item_id: Optional[int] = None,
                 limit: int = 200, offset: int = 0):
    """人工处置流水（只读）。此前 actions 只有 POST、读不出来，前端无台账可看。"""
    cond, args = " WHERE 1=1", []
    if capture_id:
        cond += " AND i.capture_id=?"
        args.append(capture_id)
    if item_id:
        cond += " AND a.item_id=?"
        args.append(item_id)
    rows = db().execute(
        "SELECT a.id, a.item_id, a.type, a.result, a.revokes, a.corrected_call_no,"
        " a.operator, a.at, a.note, i.capture_id, i.cell_id, i.seq, i.call_no, i.title_text,"
        " (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id) AS revoked"
        f" FROM actions a LEFT JOIN items i ON i.item_id=a.item_id{cond}"
        " ORDER BY a.id DESC LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
    return {"actions": [
        {**dict(r), "revoked": bool(r["revoked"]),
         "detail_url": (f"/app/c.html?capture={r['capture_id']}"
                        if r["capture_id"] else None)}
        for r in rows]}


# ── 条目与动作 ───────────────────────────────────────────────

# 人工结论：最新一条未被撤销的 review；以及是否已归位
REV_SQL = ("(SELECT a.result FROM actions a WHERE a.item_id=items.item_id AND a.type='review'"
           " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
           " ORDER BY a.id DESC LIMIT 1)")
SHELF_SQL = ("(SELECT 1 FROM actions a WHERE a.item_id=items.item_id AND a.type='reshelve'"
             " AND NOT EXISTS (SELECT 1 FROM actions r WHERE r.type='revoke' AND r.revokes=a.id)"
             " LIMIT 1)")

# 「待处理」= 没归档、也没归位。归档 = 引擎判正常(没人动) 或 人工确认/修正。
OPEN_SQL = (f" AND {SHELF_SQL} IS NULL"
            f" AND COALESCE({REV_SQL},'') NOT IN ('ok','fixed')"
            f" AND NOT (COALESCE({REV_SQL},'')='' AND items.verdict='ok')")

STATE_SQL = {
    "archived": (f" AND {SHELF_SQL} IS NULL AND (({REV_SQL} IN ('ok','fixed'))"
                 f" OR ({REV_SQL} IS NULL AND items.verdict='ok'))"),
    "todo": (f" AND {SHELF_SQL} IS NULL AND ({REV_SQL}='unreadable'"
             f" OR ({REV_SQL} IS NULL AND items.verdict='suspect'))"),
    "misplaced": f" AND {REV_SQL} IN ('misplaced','wrong') AND {SHELF_SQL} IS NULL",
    "reshelved": f" AND {SHELF_SQL} IS NOT NULL",
}

# 「当前结果」口径：同 cell_id 最新一条 status∈{ok,partial}（按 rowid，created_at 同秒会并列）。
# /items 与 /stats 只统计各格当前 capture 的条目 —— 否则重拍会把旧条目重复计入。
CURRENT_SQL = (" AND c.rowid = (SELECT MAX(c2.rowid) FROM captures c2"
               " WHERE c2.cell_id = c.cell_id AND c2.status IN ('ok','partial'))")


@app.get("/api/v1/items")
def list_items(verdict: Optional[str] = None, open: Optional[int] = None,
               state: Optional[str] = None, sort: str = "target",
               q: Optional[str] = None, page: int = 1, page_size: int = 50):
    sql = ("SELECT items.* FROM items JOIN captures c ON c.capture_id=items.capture_id"
           " WHERE c.status IN ('ok','partial')" + CURRENT_SQL)
    args = []
    if verdict:
        sql += " AND items.verdict=?"
        args.append(verdict)
    if state in STATE_SQL:
        sql += STATE_SQL[state]
    elif open:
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
    items = [_item_dict(r) for r in rows]
    idx = _catalog_index([i["call_no"] for i in items])
    for i in items:
        i["catalog"] = idx.get(norm_callno(i["call_no"]), []) if i["call_no"] else []
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@app.post("/api/v1/items/{item_id}/actions")
def post_action(item_id: int, payload: dict):
    """人工处置。四种结论对应页面上的四类动作：

    review+ok        → 确认无误（归档）
    review+fixed     → 识别读错、但书确实在本格：带 corrected_call_no 改值（归档）
    review+misplaced → 错架（红），响应里回「应归哪一格」
    review+unreadable→ 读不出（仍待处理）
    reshelve         → 错架已归位
    revoke           → 撤销上一条（追加，不删历史）
    """
    it = db().execute("SELECT item_id, call_no, cell_id FROM items WHERE item_id=?",
                      (item_id,)).fetchone()
    if not it:
        return err(404, "NOT_FOUND", f"item {item_id} 不存在")
    typ = payload.get("type")
    if typ not in ("review", "reshelve", "revoke"):
        return err(400, "BAD_ACTION", "type 必须是 review|reshelve|revoke")
    result = payload.get("result")
    corrected = (payload.get("corrected_call_no") or "").strip() or None
    if typ == "review":
        if result == "wrong":                     # 旧值兼容
            result = "misplaced"
        if result not in ("ok", "fixed", "misplaced", "unreadable"):
            return err(400, "BAD_ACTION",
                       "review 的 result 必须是 ok|fixed|misplaced|unreadable")
        if result == "fixed" and not corrected:
            return err(400, "BAD_ACTION", "确认「识别错但书在本格」时必须给 corrected_call_no")
    if typ == "reshelve":
        result = "done"
    revokes = payload.get("revokes")
    if typ == "revoke" and not revokes:
        return err(400, "BAD_ACTION", "revoke 必须带 revokes（被撤销的 action id）")
    with _db_lock:
        cur = db().execute(
            "INSERT INTO actions(item_id,type,result,revokes,corrected_call_no,operator,at,note)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (item_id, typ, result, revokes, corrected,
             payload.get("operator"), now(), payload.get("note")))
        db().commit()
    out = {"action_id": cur.lastrowid, "item_id": item_id, "type": typ, "result": result,
           "corrected_call_no": corrected}
    if typ == "review" and result in ("fixed", "misplaced") and corrected:
        # 人工给了正确索书号 → 查书目库补正确书名（同名复本有多种书名时不猜）
        key = norm_callno(corrected)
        rows = db().execute(
            "SELECT DISTINCT title FROM catalog WHERE call_no=? AND title IS NOT NULL",
            (key,)).fetchall()
        titles = {r["title"] for r in rows}
        if len(titles) == 1:
            title = titles.pop()
            bars = db().execute(
                "SELECT barcode FROM catalog WHERE call_no=? LIMIT 2", (key,)).fetchall()
            with _db_lock:
                db().execute("UPDATE items SET corrected_title=?, barcode=? WHERE item_id=?",
                             (title, bars[0]["barcode"] if len(bars) == 1 else None, item_id))
                db().commit()
            out.update({"catalog_title": title, "title_final": title})
        elif len(titles) > 1:
            out["catalog_titles"] = sorted(titles)
            out["catalog_note"] = f"库里这个索书号有 {len(titles)} 种书名，没自动填"
        else:
            out["catalog_note"] = "库里查不到这个索书号，没补书名"
        out["suggest"] = _resolve_cell(corrected)
    elif typ == "review" and result == "misplaced":
        out["suggest"] = _resolve_cell(it["call_no"])
    return out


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
    """按流程状态汇总：归档(绿) / 待处理(黄) / 错架(红) / 已归位。"""
    cond, args = "", []
    if round_id:
        cond, args = " AND round_id=?", [round_id]
    total_cells = db().execute("SELECT COUNT(*) FROM cells WHERE active=1").fetchone()[0]
    scanned = db().execute(
        f"SELECT COUNT(DISTINCT cell_id) FROM captures WHERE status IN ('ok','partial')"
        f" AND cell_id IS NOT NULL{cond}", args).fetchone()[0]

    rows = db().execute(
        "SELECT items.verdict,"
        f" {REV_SQL} AS review,"
        f" {SHELF_SQL} AS shelf"
        " FROM items JOIN captures c ON c.capture_id=items.capture_id"
        " WHERE c.status IN ('ok','partial')" + CURRENT_SQL).fetchall()
    agg = {"archived": 0, "todo": 0, "misplaced": 0, "reshelved": 0}
    for r in rows:
        st = _state_of({"verdict": r["verdict"], "review": r["review"],
                        "reshelved": r["shelf"]})
        if st in ARCHIVED_STATES:
            agg["archived"] += 1
        elif st == "reshelved":
            agg["reshelved"] += 1
        elif st == "misplaced":
            agg["misplaced"] += 1
        else:
            agg["todo"] += 1

    sides = [dict(r) for r in db().execute(
        "SELECT side, COUNT(*) AS cells,"
        " SUM(CASE WHEN cell_id IN (SELECT DISTINCT cell_id FROM captures"
        "   WHERE status IN ('ok','partial')) THEN 1 ELSE 0 END) AS scanned"
        " FROM cells WHERE active=1 GROUP BY side")]
    return {"scanned_cells": scanned, "total_cells": total_cells,
            "coverage": round(scanned / total_cells, 3) if total_cells else 0,
            "archived": agg["archived"], "todo": agg["todo"],
            "misplaced_open": agg["misplaced"], "reshelved": agg["reshelved"],
            # 兼容旧前端字段：suspect_open = 所有还没归档的（含读不出）
            "suspect_open": agg["todo"],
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
