# -*- coding: utf-8 -*-
"""把一批照片灌进系统，打印每一格读到了什么。

用法（项目根目录）：
    python -m booksync.tools.ingest data/book/1处理.jpg
    python -m booksync.tools.ingest <目录>              # 递归找 jpg/png
    python -m booksync.tools.ingest <目录> --dry-run     # 只解条码，不跑识别

它不启服务、不开端口，就是一条"图 → 库 → 屏幕"的直线。
用来验证拍的东西有没有用，比先搭一套 Web 服务实在。

注意：重复跑同一张图会被 UNIQUE 拦下（同轮同图只处理一次）。
要重跑，换一批新照片，或者清掉 booksync/data/booksync.db 里的扫描记录。
"""
import argparse
import sys
from pathlib import Path
from typing import List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from booksync.core.app.container import build          # noqa: E402
from booksync.core.types.exception import DuplicateImageError  # noqa: E402

SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp"}


def expand(inputs: List[str]) -> List[Path]:
    out: List[Path] = []
    for s in inputs:
        p = Path(s)
        if p.is_dir():
            out.extend(sorted(q for q in p.rglob("*") if q.suffix.lower() in SUFFIXES))
        elif p.is_file():
            out.append(p)
        else:
            print(f"跳过（找不到）：{s}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="灌图并打印识别结果")
    ap.add_argument("inputs", nargs="+", help="图片或目录")
    ap.add_argument("--operator", default=None, help="谁拍的（记进 scans.operator）")
    ap.add_argument("--dry-run", action="store_true", help="只解条码、校验，不跑识别")
    args = ap.parse_args()

    paths = expand(args.inputs)
    if not paths:
        print("没有可处理的图片")
        return 1

    c = build()
    print(f"库：{c.conn.execute('PRAGMA database_list').fetchone()[2]}")
    print(f"格位总数：{c.locations.count_cells()}  待处理：{len(paths)} 张\n")

    ok = rejected = failed = 0
    for i, p in enumerate(paths, 1):
        print(f"[{i}/{len(paths)}] {p.name}")
        try:
            scan = c.scan_service.submit(p.read_bytes(), operator=args.operator)
        except DuplicateImageError as e:
            print(f"    ↳ 这张图本轮传过了（scan_id={e.scan_id}），跳过\n")
            continue
        except Exception as e:                      # noqa: BLE001
            print(f"    ↳ 提交失败：{type(e).__name__}: {e}\n")
            failed += 1
            continue

        if scan.is_rejected:
            print(f"    ↳ 打回（scan_id={scan.scan_id}）")
            for r in scan.reject_reasons:
                print(f"      · {r.code.value}：{r.message}")
            print()
            rejected += 1
            continue

        print(f"    ↳ scan_id={scan.scan_id} · 格位 {scan.cell_code}")
        if args.dry_run:
            print()
            ok += 1
            continue

        try:
            done = c.reading_service.process(scan.scan_id)
        except Exception as e:                      # noqa: BLE001
            print(f"    ↳ 识别失败：{type(e).__name__}: {e}\n")
            failed += 1
            continue

        obs = c.scans.observations_of(done.scan_id)
        with_no = [o for o in obs if o.cls_raw]
        print(f"    ↳ 读到 {len(obs)} 条 · 有索书号 {len(with_no)} · "
              f"读全 {sum(1 for o in obs if o.is_complete)} · {done.elapsed_ms} ms")
        for n, o in enumerate(obs, 1):
            mark = "" if o.is_complete else "   ← 不全"
            print(f"       {n:>2}. x={o.x:>7.0f}  {o.call_no or '（无索书号）'}{mark}")
        print()
        ok += 1

    print(f"完成：成功 {ok} · 打回 {rejected} · 失败 {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
