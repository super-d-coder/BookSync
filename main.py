# -*- coding: utf-8 -*-
"""BookSync 启动入口。

就这一条：

    python main.py

它自己找对的 Python 环境，你不用记 venv 路径：
    1. 项目内的 .venv（队友跑一次 setup.bat 建出来的）
    2. 本机的 paddle-gpu 环境（开发机上已经有）
    3. 当前解释器（前提是依赖已经装齐）

当前解释器缺依赖时，它会用上面找到的那个重新执行自己 —— 所以
"用错 python 了"这件事不会再变成一个报错。

参数：
    --port 8001     换端口（默认 8000，被占就自动往后找）
    --check         只检查环境，不启动服务
"""
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 按优先级排：项目内 venv 优先，其次本机开发环境
CANDIDATES = [
    ROOT / ".venv" / "Scripts" / "python.exe",
    ROOT / ".venv" / "bin" / "python",
    Path(r"C:\Users\li119\.workbuddy\binaries\python\envs\paddle-gpu\Scripts\python.exe"),
]


def _has_deps() -> bool:
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        import cv2  # noqa: F401
        import zxingcpp  # noqa: F401
        # 默认 OCR 后端是 onnx（CPU），它靠 rapidocr。不查这一项的话，
        # 一个"看着依赖都齐"的环境会正常起服务、第一批照片才炸在 worker 里。
        # 走 GPU 的人（BOOKSYNC_OCR_BACKEND=paddle）可以不管这一项，
        # 但那时缺 paddle 也会同样炸，所以这里按**默认配置**查。
        if (os.environ.get("BOOKSYNC_OCR_BACKEND") or "onnx").strip().lower() == "onnx":
            import rapidocr  # noqa: F401
        return True
    except Exception:
        return False


def _pick_python() -> Path | None:
    me = Path(sys.executable).resolve()
    for p in CANDIDATES:
        try:
            if p.exists() and p.resolve() != me:
                return p
        except OSError:
            continue
    return None


def _port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _lan_ip() -> str | None:
    """本机在局域网里的地址。

    不能用 `gethostbyname(gethostname())`：那玩意儿在多网卡/校园网下经常
    返回 127.0.0.1 或者一个没人能到的地址。这里用一个 UDP "连接"让系统
    自己挑出口网卡 —— **不发任何包**，断网也能用，只是让内核选出源地址。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()


def _probe(port: int) -> str:
    """这个端口上是什么：'free' / 'booksync' / 'other'。

    为什么要分辨：以前端口被占会自动往后挪（8000→8001），结果**开第二个实例
    不报错、只是悄悄变慢** —— 每个进程都开 8 个 OCR 线程，两个一起跑速度掉
    3~4 倍（实测同一张图 5.6s → 20.5s，2026-11-04 踩过）。
    所以现在默认端口被占就退出，并且说清楚是被谁占的。
    """
    if not _port_busy(port):
        return "free"
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/rounds", timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        # BookSync 的 /rounds 返回列表，元素带 round_id
        if isinstance(data, list) and (not data or "round_id" in data[0]):
            return "booksync"
    except Exception:                        # noqa: BLE001
        pass
    return "other"


def _find_running(start: int = 8000, end: int = 8010):
    """机器上是不是已经有一个 BookSync 在跑？返回它的端口，没有就 None。

    **不管你想开在哪一个端口**，只要已经有一个在跑就拒绝 —— 否则
    `--port 8001` 就成了后门，照样两个进程抢 CPU。
    """
    for p in range(start, end + 1):
        if _port_busy(p) and _probe(p) == "booksync":
            return p
    return None


def main() -> int:
    args = sys.argv[1:]
    if "--check" in args:
        print("当前解释器：", sys.executable)
        print("依赖齐了吗：", "是" if _has_deps() else "否")
        alt = _pick_python()
        print("会切到：", alt or "（不用切）")
        return 0

    # 依赖不全 → 换一个装了依赖的解释器重新执行自己
    if not _has_deps():
        alt = _pick_python()
        if alt is None:
            print("=" * 56)
            print("依赖没装。先跑一次：")
            print("    python -m venv .venv")
            print(r"    .venv\Scripts\python.exe -m pip install -r requirements.txt")
            print("（或者双击 setup.bat，它做的就是这两步）")
            print("=" * 56)
            return 1
        print(f"用 {alt} 启动 ...", flush=True)
        # 不能用 os.execv：Windows 上它是"起新进程再退出自己"，
        # 父进程一退，托管环境（IDE / 后台任务）就认为服务结束了。
        import subprocess
        return subprocess.call([str(alt), str(Path(__file__).resolve()), *args],
                               cwd=str(ROOT))

    port = 8000
    if "--port" in args:
        port = int(args[args.index("--port") + 1])

    # 端口被占就退出，**不自动往后挪**：两个实例会各开 8 个 OCR 线程抢 CPU，
    # 速度掉 3~4 倍，而且界面上完全看不出来（只会觉得"今天特别慢"）。
    running = _find_running()
    if running is not None:
        print("=" * 56)
        print(f"  已经有一个 BookSync 在跑（端口 {running}）—— 不重复启动。")
        print("  两个进程会各开 8 个 OCR 线程抢 CPU，速度掉 3~4 倍。")
        print("  先停掉那个（它的窗口按 Ctrl+C），再运行这一个。")
        print("=" * 56)
        return 1
    if _port_busy(port):
        print("=" * 56)
        print(f"  端口 {port} 被别的程序占用了。")
        print(f"  换一个端口：python main.py --port {port + 1}")
        print("=" * 56)
        return 1

    sys.path.insert(0, str(ROOT))
    if hasattr(sys.stdout, "reconfigure"):
        # line_buffering：被重定向到文件/管道时（双击 bat、后台任务）也能立刻看到
        # 启动横幅 —— 否则"手机访问 http://..." 这行会卡在缓冲区里，人以为没打出来。
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    import uvicorn
    # 必须用模块里那一个 app，不能再调一次 create_app()：
    # 模块级 `app = create_app()` 在 import 时已经建好、并且已经起了后台识别线程。
    # 再建第二个 = 两个 worker 抢同一个队列、两条数据库连接，
    # 而且 uvicorn 跑的是第二个，第一个线程永远没人管。
    from booksync.core.app.main import app

    lan = _lan_ip()
    print("=" * 56)
    print("  BookSync 清点")
    print(f"  管理端    http://localhost:{port}")
    print(f"  拍摄端    http://localhost:{port}/m.html")
    print(f"  接口文档  http://localhost:{port}/docs")
    print("-" * 56)
    if lan:
        # 现场第一件事就是这个地址：手机浏览器打开它，返回 {"ok":true} 才算通。
        print(f"  手机访问  http://{lan}:{port}/m.html")
        print(f"  连通自检  http://{lan}:{port}/api/v1/health")
        print("  （校园网/防火墙可能拦：打不开见下面那行）")
    else:
        print("  手机访问  用 ipconfig 查本机 IPv4，把上面的 localhost 换成它")
    print("-" * 56)
    print("  手机打不开？用管理员命令行放行一次端口（只需一次）：")
    print(f'    netsh advfirewall firewall add rule name="BookSync {port}" '
          f"dir=in action=allow protocol=TCP localport={port}")
    print("  还不行就是校园网做了客户端隔离，改用手机热点让电脑连上。")
    print("=" * 56)

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
