# -*- coding: utf-8 -*-
"""端到端入口：读格位码 -> 扫书标带 / 书脊带 -> 装配 -> 对真值评估 -> 出报告。

用法（在项目根目录）：
    python -m booksync.core.infrastructure.recognizer.engine.run_all                          # 默认跑 data/book/1.jpg
    python -m booksync.core.infrastructure.recognizer.engine.run_all data/book/2.jpg
    python -m booksync.core.infrastructure.recognizer.engine.run_all data/book/1处理.jpg --label 1760 2200 --spine 125 1760
    python -m booksync.core.infrastructure.recognizer.engine.run_all --fresh                  # 忽略扫描缓存，重新跑 OCR
    python -m booksync.core.infrastructure.recognizer.engine.run_all --no-truth               # 没有真值的图，只出结果不评估

两条带子的 y 范围默认取 config.py（针对 1.jpg 标定）。换一张构图不同的图时，
用 --label / --spine 覆盖即可 —— 这是目前唯一需要人工介入的地方。

扫描结果会缓存到 out/<图名>_<带名>_scan.json：改装配/规则时可直接复用，
不必每次重跑 PaddleOCR（一次约 1 分钟）。
"""
import json
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


from . import config as C  # noqa: E402
from . import locate, rules, scan  # noqa: E402
from .build import build_records  # noqa: E402


def write_image(path, img):
    """存图；imwrite 不认 Windows 中文路径，走 imencode。"""
    import cv2
    ok, buf = cv2.imencode(Path(path).suffix or ".png", img)
    if ok:
        Path(path).write_bytes(buf.tobytes())


def draw_overlay(img, records, path, band):
    """把结果画回原图：绿线=分类号位置，橙线=种次号位置。用于肉眼核对 x 归因。"""
    import cv2
    vis = img.copy()
    y0, y1 = band
    for r in records:
        xc = int(r["cls_at"])
        cv2.line(vis, (xc, y0), (xc, y1), (0, 180, 0), 4)
        if r["cutter"]:
            xu = int(r["cutter_at"])
            cv2.line(vis, (xu, y0), (xu, y1), (230, 120, 0), 4)
        cv2.putText(vis, str(r["index"]), (int(r["x"]) - 22, max(40, y0 - 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 220), 4)
    write_image(path, vis)


def hits_to_json(hits):
    return [{"x": h.x, "y": h.y, "text": h.text, "score": h.score, "seg": h.seg,
             "h": getattr(h, "h", 0.0), "variant": getattr(h, "variant", "orig")}
            for h in hits]


def hits_from_json(data):
    return [scan.Hit(**{k: v for k, v in h.items()
                        if k in ("x", "y", "text", "score", "seg", "h", "variant")})
            for h in data]


def scan_cached(img, stem, band_name, y0, y1, zoom, fresh, variants=None):
    """扫描一条带；每一路变体各自落盘缓存，读回来后投票合并。

    分开缓存的好处：调投票容差 / 下游装配规则时不用重跑 OCR。
    有分歧的位置再走第三路（原图裁小窗放大重读）仲裁，3 选 2 定胜负。
    """
    variants = variants or ["orig"]
    C.OUT_DIR.mkdir(parents=True, exist_ok=True)
    per = {}
    for v in variants:
        cp = C.OUT_DIR / f"{stem}_{band_name}_{y0}-{y1}_seg{C.NSEG}_{C.OCR_MODEL}_{v}_scan.json"
        if cp.exists() and not fresh:
            hits = hits_from_json(json.loads(cp.read_text(encoding="utf-8")))
            print(f"    复用缓存 {cp.name}（{len(hits)} 块）")
        else:
            hits = scan.scan_band(img, y0, y1, zoom=zoom, variants=[v])
            cp.write_text(json.dumps(hits_to_json(hits), ensure_ascii=False), encoding="utf-8")
        per[v] = hits
    merged, disputes = scan.merge_variants_all(list(per.values()))
    if disputes:
        # 按簇内最高分排序，只裁最有把握的 max_windows 个窗（垃圾分歧不配占用推理）
        disputes.sort(key=lambda cl: max(h.score for h in cl), reverse=True)
        t0 = time.time()
        crop_hits = scan.third_pass(img, y0, y1, disputes)
        # 只保留争议点 ±8px 内的第三路读数：裁窗难免带到邻行，
        # 邻行的重读只会制造「重影记录」（实测多出一条 J732.5）。
        spans = [(min(h.x for h in cl) - 8, max(h.x for h in cl) + 8)
                 for cl in disputes]
        crop_hits = [h for h in crop_hits
                     if any(lo <= h.x <= hi for lo, hi in spans)]
        print(f"    第三路仲裁：{len(disputes)} 处分歧 → 采信 {len(crop_hits)} 块"
              f"（{time.time() - t0:.1f}s）")
        if crop_hits:
            merged, _ = scan.merge_variants_all(list(per.values()) + [crop_hits])
    return merged


def parse_bands(argv):
    """--label y0 y1 / --spine y0 y1 覆盖 config 默认值。"""
    band = {"label": tuple(C.BAND_LABEL), "spine": tuple(C.BAND_SPINE)}
    for key in ("label", "spine"):
        flag = f"--{key}"
        if flag in argv:
            i = argv.index(flag)
            band[key] = (int(argv[i + 1]), int(argv[i + 2]))
    return band


def fmt(v):
    return "-" if v is None else f"{v:.2f}"


def run(img_path, bands=None, fresh=False, use_truth=True,
        main_class=rules.MAIN_CLASS_DEFAULT):
    """可 import 的端到端入口（服务端用）。返回与 <stem>_result.json 同构的 dict。

    bands: {"label": (y0,y1), "spine": (y0,y1)} 手工覆盖；None = 自动定位。
    main_class: 本面的主类字母（"J"/"I"…）。分类号判别全靠它 ——
                传错面的类，整面 0 本（实测 25A 传 J 时 58 段文字全落空）。
    产物照常落盘到 C.OUT_DIR（结果 json + overlay 调试图）。
    """
    import time as _time
    img_path = Path(img_path)
    stem = img_path.stem

    t0 = _time.time()
    # 预热线程：import + 构建 OCR 实例（约 6s）与读图/条码/定位完全重叠
    scan.prewarm()
    img = scan.load_image(img_path)
    if img is None:
        raise SystemExit(f"读不到图片：{img_path}")
    H, W = img.shape[:2]
    print(f"图片：{img_path}  ({W} x {H})")

    codes = scan.read_cell_codes(img)
    print(f"格位码（层板上的 Code128）：{codes if codes else '未解出'}")

    # 带范围：手工覆盖优先，否则自动定位（靠层板 + 条码，无需人工量）
    if bands:
        band = dict(bands)
        print(f"带范围：手工指定  label={band['label']}  spine={band['spine']}")
    else:
        loc = locate.locate_bands(img, verbose=True)
        if loc is None:
            raise SystemExit("自动定位失败，请用 --label / --spine 手工指定")
        print(f"带范围：自动定位（依据 {loc.source}）")
        print(f"    {loc}")
        band = {"label": tuple(loc.label), "spine": tuple(loc.spine)}
    t_locate = _time.time()

    print(f"\n[1/2] 扫书标带（索书号）  y={band['label']}   路数：{'+'.join(C.VOTES)}")
    lab = scan_cached(img, stem, "label", *band["label"],
                      zoom=C.LABEL_ZOOM, fresh=fresh, variants=C.VOTES)

    print(f"\n[2/2] 扫书脊带（书名）    y={band['spine']}   路数：{'+'.join(C.VOTES)}")
    spn = scan_cached(img, stem, "spine", *band["spine"],
                      zoom=C.SPINE_ZOOM, fresh=fresh, variants=C.VOTES)
    t_scan = _time.time()

    built = build_records(lab, spn, main_class)
    records = built["records"]

    # ── 0 本自救：书标带切偏时的比例带重扫 ──
    # locate 的老假设是"图里有上下两条层板"（整带图成立）。新拍摄流程裁出的
    # 单格图只有一条层板边，定位会把书标带切到标签下方 —— 实测 25A-3-2：
    # 书标带 0 块、书脊带 102 块，索书号明明整排在 y≈600-660（图高 738）。
    # 三组实测数据的标签带都在图高 70%~93%（标签贴书脊下端，构图使然），
    # 所以 records=0 且书脊带文字很多时，按比例带重扫一次。
    if not records and len(spn) >= 20:
        ry0, ry1 = int(H * 0.68), int(H * 0.94)
        print(f"\n[自救] 书标带 0 块但书脊带 {len(spn)} 块 —— 定位疑似切偏，"
              f"按比例带 y=({ry0},{ry1}) 重扫书标带")
        lab2 = scan_cached(img, stem, "label_ratio", ry0, ry1,
                           zoom=C.LABEL_ZOOM, fresh=fresh, variants=C.VOTES)
        built2 = build_records(lab2, spn, main_class)
        if len(built2["records"]) > len(records):
            print(f"[自救] 重扫得到 {len(built2['records'])} 条 —— 采纳")
            built, records = built2, built2["records"]
            band["label"] = (ry0, ry1)          # 产物与 overlay 跟着新带走

    # 单调性纠错：书按索书号递增排列，逆序点几乎必然是读错 ——
    # 尝试单字符形近替换恢复单调，只在替换唯一时才动，否则仅标记。
    from . import correct
    nfix, namb = correct.apply(records)
    # 复本交叉对齐：相邻同种次号的复本，类号只差一个形近字符时，
    # 把破坏单调的那本对齐到另一本（实测 J852/X506 -> J652/X506）。
    nfix += correct.dup_align(records)
    # 未配对种次号反推：某条记录的首字母是被猜的（有候选），
    # 而未配对的那个读数恰好等于其中一个候选 -> 采信（实测 O705-3 -> D705-3）。
    nfix += correct.dup_cutter_fix(records, built["unmatched_cutter"])
    if nfix or namb:
        print(f"\n纠错：单调性/复本对齐共修正 {nfix} 处 · 存疑标记 {namb} 处")

    print(f"\n配对方式：{built['pairing']}    得到 {len(records)} 条")
    print(f"\n{'#':>3} {'x':>6}  {'索书号':<22} {'分类':<6}{'种次':<6} {'书名（书脊带）':<26} 标记")
    print("-" * 108)
    for r in records:
        flags = ",".join(r["flags"]) if r["flags"] else ""
        print(f"{r['index']:>3} {r['x']:>6.0f}  {r['call_no']:<22} "
              f"{fmt(r['cls_score']):<6}{fmt(r['cutter_score']):<6} "
              f"{(r['title_text'][:24] or '-'):<26} {flags}")

    if built["unmatched_cutter"]:
        print(f"\n未能配对的种次号（缺口台账）共 {len(built['unmatched_cutter'])} 个：")
        for u in built["unmatched_cutter"]:
            print(f"    x={u['x']:>6.0f}  {u['text']}")
    if built["spine_only"]:
        print(f"\n书脊带中吸不上记录的文字 {len(built['spine_only'])} 块")

    stats = None
    if use_truth and C.TRUTH_FILE.exists():
        truth = json.loads(C.TRUTH_FILE.read_text(encoding="utf-8"))
        stats = rules.counters(records, truth["books"])
        print("\n=== 对真值评估 ===")
        print(f"真值 {stats['truth_total']} 本 · 我们给出 {stats['pred_total']} 条")
        print(f"  索书号完全正确（一字不差）{stats['matched']} 本   {stats['match_rate']}")
        print(f"  分类号正确（宽松参考）    {stats['matched_cls']} 本   {stats['cls_rate']}")
        if stats["missed"]:
            print(f"漏读/未对齐 {len(stats['missed'])}：{stats['missed']}")
        if stats["extra"]:
            print(f"多读/未对齐 {len(stats['extra'])}：{stats['extra']}")

    result = {"image": str(img_path), "bands": band, "cell_codes": codes,
              "pairing": built["pairing"], "records": records,
              "unmatched_cutter": built["unmatched_cutter"],
              "spine_only": built["spine_only"],
              "label_other": built["label_other"], "eval": stats}
    C.OUT_DIR.mkdir(parents=True, exist_ok=True)
    (C.OUT_DIR / f"{stem}_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    draw_overlay(img, records, C.OUT_DIR / f"{stem}_overlay.jpg", band["label"])
    t_end = _time.time()
    print(f"\n结果已写入 {C.OUT_DIR}")
    print(f"耗时：定位 {t_locate - t0:.1f}s · 扫描 {t_scan - t_locate:.1f}s · "
          f"装配评估 {t_end - t_scan:.1f}s · 总计 {t_end - t0:.1f}s")
    return result


def main():
    argv = sys.argv[1:]
    skip = set()
    for key in ("label", "spine"):
        flag = f"--{key}"
        if flag in argv:
            i = argv.index(flag)
            skip.update(argv[i + 1:i + 3])
    if "--nseg" in argv:
        i = argv.index("--nseg")
        C.NSEG = int(argv[i + 1])
        skip.add(argv[i + 1])
    if "--model" in argv:
        i = argv.index("--model")
        C.OCR_MODEL = argv[i + 1]
        skip.add(argv[i + 1])
    if "--det-limit" in argv:
        i = argv.index("--det-limit")
        C.DET_LIMIT = int(argv[i + 1])
        skip.add(argv[i + 1])
    args = [a for a in argv if not a.startswith("--") and a not in skip]
    fresh = "--fresh" in argv
    use_truth = "--no-truth" not in argv
    img_path = Path(args[0]) if args else (C.DATA_DIR / "1.jpg")

    bands = None
    if any(f"--{k}" in argv for k in ("label", "spine")):
        bands = parse_bands(argv)
    run(img_path, bands=bands, fresh=fresh, use_truth=use_truth)


if __name__ == "__main__":
    main()
