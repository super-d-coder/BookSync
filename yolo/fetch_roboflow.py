# -*- coding: utf-8 -*-
"""Roboflow 数据集下载器：分片并发 + 直连 GCS + 自动续签 + 断点续传。

为什么需要它（都是实测踩出来的）：
  1. Roboflow 的 /ds/xxx 只是 302 跳板，真实文件在 storage.googleapis.com 的
     **签名 URL，15 分钟过期**。单线程 94 KB/s，628MB 要 2 小时。
  2. 直连 GCS 可用且支持 Range（206）；本地代理反而只有 44 KB/s → 必须 trust_env=False。
  3. 签名过期后段请求返回 **HTTP 400**（不是 403），必须重新拿签名。
     v1 第一次跑就是卡在 73.8%（486MB）时签名到期，后 21 段全 400 —— 所以这里加了
     GcsLink 自动续签 + .part 断点续传，重跑只补缺的段。

用 requests 而不是 urllib：本机 urllib 走代理时 TLS 握手必超时（`_ssl.c:1015`），
curl 和 requests 都正常。换库比调 SSL 上下文省事。

用法：
  python _archive/yolo/fetch_roboflow.py --workspace book-detection \
      --project book-spine-detection-p2 --version 1 --format yolov11 \
      --out _archive/datasets/rf_spine_v1 --threads 12 --seg-mb 8
  # 中断后直接重跑同一条命令，会跳过完整的段
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

KEY_FILE = Path(__file__).resolve().parent.parent.parent / ".workbuddy" / "roboflow_key.txt"
_local = threading.local()
_print_lock = threading.Lock()


def _direct() -> requests.Session:
    """直连 GCS 用：trust_env=False 忽略 HTTP(S)_PROXY。"""
    if not hasattr(_local, "direct"):
        s = requests.Session()
        s.trust_env = False
        _local.direct = s
    return _local.direct


def read_key() -> str:
    if not KEY_FILE.exists():
        raise SystemExit(f"缺少 key 文件：{KEY_FILE}")
    return KEY_FILE.read_text(encoding="utf-8").strip()


class GcsLink:
    """签名 URL 会在 15 分钟后失效，段请求会返回 HTTP 400。这里负责续签。"""

    def __init__(self, api_key: str, ws: str, proj: str, ver: str, fmt: str):
        self.args = (api_key, ws, proj, ver, fmt)
        self._url: str | None = None
        self._lock = threading.Lock()
        self._refreshes = 0
        self.refresh()

    def refresh(self) -> str:
        with self._lock:
            self._url, _, _ = resolve_gcs_url(*self.args)
            self._refreshes += 1
            if self._refreshes > 1:
                print(f"\n[fetch] 签名过期，已续签（第 {self._refreshes} 次）", flush=True)
            return self._url

    def get(self) -> str:
        with self._lock:
            return self._url or ""


def resolve_gcs_url(api_key: str, ws: str, proj: str, ver: str, fmt: str):
    s = requests.Session()          # 走环境代理（Roboflow 只在代理后面能通）
    api = f"https://api.roboflow.com/{ws}/{proj}/{ver}/{fmt}?api_key={api_key}"
    r = s.get(api, timeout=90)
    if r.status_code != 200:
        raise SystemExit(f"API {r.status_code}: {r.text[:300]}")
    meta = r.json()
    exp = meta.get("export") or {}
    if "link" not in exp:
        raise SystemExit(f"导出未就绪：{json.dumps(meta, ensure_ascii=False)[:400]}")
    size = int(float(exp.get("size", 0)) * 1024 * 1024)
    r2 = s.get(exp["link"], allow_redirects=False, timeout=60, headers={"User-Agent": "curl/8"})
    gcs = r2.headers.get("Location")
    if r2.status_code not in (301, 302, 303, 307, 308) or not gcs:
        raise SystemExit(f"预期 302，实际 {r2.status_code}，Location={gcs}")
    return gcs, size, meta


def fetch_segment(link: GcsLink, start: int, end: int, dst: Path, retries: int = 6) -> int:
    want = end - start + 1
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = _direct().get(link.get(), headers={"Range": f"bytes={start}-{end}",
                                                   "User-Agent": "curl/8"},
                              stream=True, timeout=(30, 180))
            if r.status_code in (400, 401, 403):
                # 签名过期。重签后再来，不算失败次数里的普通错误。
                link.refresh()
                time.sleep(0.8)
                continue
            if r.status_code not in (200, 206):
                raise IOError(f"HTTP {r.status_code}")
            got = 0
            with open(dst, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    if chunk:
                        f.write(chunk)
                        got += len(chunk)
            if got != want:
                raise IOError(f"长度不符 {got}/{want}")
            return got
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0 * (attempt + 1))
    raise IOError(f"段 {start}-{end} 失败: {last}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--format", default="yolov11")
    ap.add_argument("--out", required=True)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--seg-mb", type=int, default=8)
    ap.add_argument("--keep-zip", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="丢掉已有分片重来")
    args = ap.parse_args()

    key = read_key()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    print(f"[fetch] 请求导出 {args.workspace}/{args.project}/{args.version}/{args.format}", flush=True)
    link = GcsLink(key, args.workspace, args.project, args.version, args.format)
    _, size, meta = resolve_gcs_url(key, args.workspace, args.project, args.version, args.format)
    if size <= 0:
        raise SystemExit("拿不到文件大小")
    pj, vr = meta.get("project", {}), meta.get("version", {})
    print(f"[fetch] {size/1e6:.1f} MB | 图片 {vr.get('images')} 张 | "
          f"splits={json.dumps(vr.get('splits'))}", flush=True)
    print(f"[fetch] 类别: {json.dumps(pj.get('classes'), ensure_ascii=False)}", flush=True)

    seg = args.seg_mb * 1024 * 1024
    ranges = [(s, min(s + seg - 1, size - 1)) for s in range(0, size, seg)]
    parts_dir = out.parent / f".{out.name}_parts"
    if args.fresh and parts_dir.exists():
        shutil.rmtree(parts_dir)
    parts_dir.mkdir(parents=True, exist_ok=True)

    def part_path(i: int) -> Path:
        return parts_dir / f"{i:05d}.part"

    todo = []
    for i, (s, e) in enumerate(ranges):
        p = part_path(i)
        if p.exists() and p.stat().st_size == e - s + 1:
            continue
        todo.append(i)

    have_mb = sum(part_path(i).stat().st_size for i in range(len(ranges))
                  if part_path(i).exists()) / 1e6
    print(f"[fetch] {len(ranges)} 段 × {args.seg_mb}MB，已有 {have_mb:.1f} MB，"
          f"待下 {len(todo)} 段", flush=True)
    if not todo:
        print("[fetch] 所有段已完整，直接合并", flush=True)

    t0 = time.time()
    state = {"bytes": have_mb * 1e6}
    need_bytes = sum(ranges[i][1] - ranges[i][0] + 1 for i in todo)
    fail = []

    def work(i: int) -> int:
        s, e = ranges[i]
        n = fetch_segment(link, s, e, part_path(i))
        with _print_lock:
            state["bytes"] += n
            el = max(time.time() - t0, 1e-9)
            spd = (state["bytes"] - have_mb * 1e6) / el
            pct = state["bytes"] / size * 100
            eta = (size - state["bytes"]) / max(spd, 1) / 60
            print(f"\r  {pct:5.1f}%  {state['bytes']/1e6:6.1f}/{size/1e6:.1f} MB  "
                  f"{spd/1024:5.0f} KB/s  ETA {eta:4.1f} min   ", end="", flush=True)
        return n

    if todo:
        with ThreadPoolExecutor(max_workers=args.threads) as ex:
            futs = {ex.submit(work, i): i for i in range(len(ranges)) if i in set(todo)}
            for f in as_completed(futs):
                try:
                    f.result()
                except Exception as e:  # noqa: BLE001
                    fail.append((futs[f], repr(e)[:140]))
        print(flush=True)

    if fail:
        print(f"[fetch] {len(fail)} 段仍失败: {fail[:3]}", flush=True)
        print("[fetch] 再跑一次同一条命令即可续传（已完整的段会跳过）", flush=True)
        return 3

    zip_path = out.parent / f"{out.name}.zip"
    print(f"[fetch] 合并 → {zip_path.name}", flush=True)
    with open(zip_path, "wb") as w:
        for i in range(len(ranges)):
            with open(part_path(i), "rb") as r:
                shutil.copyfileobj(r, w, 1 << 20)
    shutil.rmtree(parts_dir)

    actual = zip_path.stat().st_size
    print(f"[fetch] 实际 {actual/1e6:.1f} MB（预期 {size/1e6:.1f}）"
          + ("  ⚠ 不一致" if abs(actual - size) > 4096 else "  ✓"), flush=True)

    print(f"[fetch] 解压 → {out}", flush=True)
    if out.exists():
        shutil.rmtree(out)
    with zipfile.ZipFile(zip_path) as z:
        n_entries = len(z.namelist())
        z.extractall(out)
    for _ in range(2):                    # Roboflow 常见多套一层目录
        inner = list(out.iterdir())
        if len(inner) == 1 and inner[0].is_dir():
            for p in inner[0].iterdir():
                shutil.move(str(p), str(out / p.name))
            inner[0].rmdir()
        else:
            break

    print(f"[fetch] 完成，{n_entries} 条目，用时 {(time.time()-t0)/60:.1f} min", flush=True)
    for p in sorted(out.iterdir())[:10]:
        print("   ", p.name, flush=True)
    if not args.keep_zip:
        zip_path.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
