# -*- coding: utf-8 -*-
"""体检：把新 runtime 里的异常拍挑出来。只读。"""
import os
import sqlite3
import statistics

DB = r"C:\Users\lenovo\Desktop\library\BookSync\data\runtime\booksync.db"
ROOT = r"C:\Users\lenovo\Desktop\library\BookSync\data\runtime"
c = sqlite3.connect("file:" + DB + "?mode=ro", uri=True)
c.row_factory = sqlite3.Row

q = lambda s, *a: c.execute(s, a).fetchall()

print("== 1. 耗时（只有 done 的有值）==")
rows = q("""select scan_id, cell_id, elapsed_ms,
   (select count(*) from observations o where o.scan_id=s.scan_id) n
   from scans s where elapsed_ms is not null order by elapsed_ms desc""")
els = [r["elapsed_ms"] for r in rows]
print("  样本 %d，中位 %.1fs，最慢 %.1fs" % (len(els), statistics.median(els) / 1000, max(els) / 1000))
print("  >30s 的：")
for r in rows:
    if r["elapsed_ms"] > 30000:
        print("    scan%-3d cell=%-6s %6.1fs  %d本" % (r["scan_id"], r["cell_id"], r["elapsed_ms"] / 1000, r["n"]))

print("== 2. 本数离群（按格比：同一格其他拍的中位）==")
by_cell = {}
for r in q("""select s.scan_id, s.cell_id, s.status,
   (select count(*) from observations o where o.scan_id=s.scan_id) n
   from scans s order by s.scan_id"""):
    by_cell.setdefault(r["cell_id"], []).append((r["scan_id"], r["status"], r["n"]))
for cell, items in sorted(by_cell.items(), key=lambda kv: str(kv[0])):
    ns = [n for _s, st, n in items if st == "done"]
    if len(ns) < 2:
        continue
    med = statistics.median(ns)
    low = [(s, n) for s, st, n in items if st == "done" and n < med * 0.6]
    if low:
        print("  cell=%-6s 该格各拍本数=%s 中位=%s 异常=%s" % (cell, ns, med, low))

print("== 3. rejected / failed 原文 ==")
for r in q("""select scan_id, cell_id, status, reject_reasons, error from scans
              where status in ('rejected','failed') order by scan_id"""):
    print("  scan%-3d %-6s %-9s reasons=%r error=%r"
          % (r["scan_id"], r["cell_id"], r["status"], (r["reject_reasons"] or "")[:60], (r["error"] or "")[:60]))

print("== 4. 处置类型 ==")
for r in q("select type, count(*) n from actions group by type order by n desc"):
    print("  %-12s %d" % (r["type"], r["n"]))

print("== 5. 图片尺寸（原图 4:3 还是条带 2:1）==")
buckets = {}
for r in q("select scan_id, image_path from scans"):
    p = os.path.join(ROOT, "scans", r["image_path"]) if r["image_path"] else None
    if p and os.path.exists(p):
        import cv2
        im = cv2.imread(p)
        if im is None:
            buckets.setdefault("读不出", []).append(r["scan_id"]); continue
        ratio = im.shape[1] / im.shape[0]
        k = "条带(<2.2)" if ratio < 2.2 else ("宽条(2.2~3)" if ratio < 3 else "极宽(>3)")
        buckets.setdefault(k, []).append(r["scan_id"])
    else:
        buckets.setdefault("缺图", []).append(r["scan_id"])
for k, v in buckets.items():
    print("  %-10s %d 拍  %s" % (k, len(v), v[:10]))

print("== 6. 同格重拍：后一次比前一次少 ===")
for cell, items in sorted(by_cell.items(), key=lambda kv: str(kv[0])):
    done = [(s, n) for s, st, n in items if st == "done"]
    for (s1, n1), (s2, n2) in zip(done, done[1:]):
        if n2 < n1 * 0.7:
            print("  cell=%-6s scan%d(%d本) -> scan%d(%d本)" % (cell, s1, n1, s2, n2))
