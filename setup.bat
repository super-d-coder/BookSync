@echo off
chcp 65001 >nul
title BookSync - 安装环境
cd /d "%~dp0"

echo ============================================
echo   BookSync 环境安装
echo ============================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 没找到 python 命令。
    echo        请先装 Python 3.10 以上，安装时勾选 "Add Python to PATH"。
    echo.
    pause
    exit /b 1
)

echo 用的 Python：
python -c "import sys; print('  ', sys.version)"
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 创建 .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建失败。
        pause
        exit /b 1
    )
) else (
    echo [1/3] .venv 已存在，跳过创建
)

echo.
echo [2/3] 升级 pip ...
".venv\Scripts\python.exe" -m pip install -U pip --quiet

echo.
echo [3/3] 安装依赖（第一次要几分钟，paddle 比较大）...
".venv\Scripts\python.exe" -m pip install -r requirements.txt

if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败，看上面红色的报错。
    pause
    exit /b 1
)

echo.
echo ============================================
echo   装好了。
echo.
echo   现在装的是 CPU 版 OCR，一张图约 1 分钟。
echo   如果有 NVIDIA 显卡，再双击 setup-gpu.bat，一张图约 12 秒。
echo.
echo   然后启动：python main.py
echo ============================================
pause
