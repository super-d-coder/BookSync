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


def _free_port(start: int = 8000, tries: int = 20) -> int:
    for p in range(start, start + tries):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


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
    port = _free_port(port)

    sys.path.insert(0, str(ROOT))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    import uvicorn
    # 必须用模块里那一个 app，不能再调一次 create_app()：
    # 模块级 `app = create_app()` 在 import 时已经建好、并且已经起了后台识别线程。
    # 再建第二个 = 两个 worker 抢同一个队列、两条数据库连接，
    # 而且 uvicorn 跑的是第二个，第一个线程永远没人管。
    from booksync.core.app.main import app

    print("=" * 56)
    print("  BookSync 清点")
    print(f"  管理端    http://localhost:{port}")
    print(f"  拍摄端    http://localhost:{port}/m.html")
    print(f"  接口文档  http://localhost:{port}/docs")
    print("  手机访问  用 ipconfig 查本机 IPv4，换成那个 IP")
    print("=" * 56)

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
