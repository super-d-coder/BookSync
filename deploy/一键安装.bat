@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title BookSync 一键安装
cd /d "%~dp0.."
set "ROOT=%CD%"

echo ============================================
echo   BookSync 一键安装
echo   安装位置：%ROOT%
echo ============================================
echo.

if not exist "main.py" (
  echo   [错误] 没找到 main.py。
  echo   deploy 文件夹必须和 main.py 放在同一层。
  echo.
  pause
  exit /b 1
)

rem ─────────────────────────────────────────────
rem  1/5  找 Python
rem ─────────────────────────────────────────────
echo [1/5] 检查 Python ...

set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo.
  echo   [错误] 这台电脑没装 Python。
  echo   装 Python 3.12（Windows installer，勾 Add python.exe to PATH）：
  echo       https://www.python.org/downloads/windows/
  echo   装完关掉这个窗口，重新双击安装。
  echo.
  pause
  exit /b 1
)

%PY% -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if errorlevel 1 (
  echo.
  echo   [错误] 找到了 python，但它不能用（要 3.10 以上）。
  echo   如果刚才弹出的是微软商店，那是 Windows 自带的占位程序，
  echo   不是真的 Python。去这里装一个：
  echo       https://www.python.org/downloads/windows/
  echo   安装时勾上 Add python.exe to PATH，装完重新双击本脚本。
  echo.
  pause
  exit /b 1
)
echo       找到：%PY%
%PY% -c "import sys; print('      版本：', sys.version.split()[0])"

rem ─────────────────────────────────────────────
rem  2/5  建虚拟环境（装到项目里，不污染系统）
rem ─────────────────────────────────────────────
echo.
echo [2/5] 准备运行环境 .venv ...
if exist ".venv\Scripts\python.exe" (
  echo       已存在，跳过创建
) else (
  %PY% -m venv .venv
  if errorlevel 1 (
    echo.
    echo   [错误] 创建 .venv 失败。
    echo   常见原因：项目放在中文/空格很多的路径，或者没有写权限。
    echo   建议整个文件夹放在 D:\BookSync 这种短路径下。
    echo.
    pause
    exit /b 1
  )
  echo       已创建
)

rem ─────────────────────────────────────────────
rem  3/5  装依赖（有离线包就全程不联网）
rem ─────────────────────────────────────────────
echo.
echo [3/5] 安装依赖 ...
if exist "deploy\wheels\*.whl" (
  echo       发现离线包 deploy\wheels，先按离线装
  ".venv\Scripts\python.exe" -m pip install --no-index --find-links "deploy\wheels" -r requirements-deploy.txt
  if errorlevel 1 (
    echo.
    echo       离线包装不上（多半是 Python 版本和离线包不一致）。
    echo       改成联网安装，需要这台电脑能上网 ...
    ".venv\Scripts\python.exe" -m pip install -r requirements-deploy.txt
  )
) else (
  echo       没有离线包，联网安装（第一次约 3~10 分钟）
  ".venv\Scripts\python.exe" -m pip install -r requirements-deploy.txt
)
if errorlevel 1 (
  echo.
  echo   [错误] 依赖没装上，看上面最后几行红字。
  echo   没网的话：在能上网的电脑上跑 deploy\打包离线依赖.bat，
  echo             把生成的 deploy\wheels 整个拷过来，再双击本脚本。
  echo.
  pause
  exit /b 1
)

rem ─────────────────────────────────────────────
rem  4/5  自检
rem ─────────────────────────────────────────────
echo.
echo [4/5] 自检 ...
".venv\Scripts\python.exe" main.py --check
if errorlevel 1 (
  echo.
  echo   [错误] 自检没过。把上面几行发给开发。
  echo.
  pause
  exit /b 1
)

rem ─────────────────────────────────────────────
rem  5/5  防火墙 + 桌面快捷方式 + 开机自启
rem ─────────────────────────────────────────────
echo.
echo [5/5] 防火墙 / 快捷方式 ...
net session >nul 2>&1
if errorlevel 1 (
  echo       不是管理员：防火墙跳过。
  echo       第一次启动如果弹“Windows 安全警报”，点“允许访问”。
) else (
  netsh advfirewall firewall delete rule name="BookSync 8000" >nul 2>&1
  netsh advfirewall firewall add rule name="BookSync 8000" dir=in action=allow protocol=TCP localport=8000 >nul
  echo       已放行 TCP 8000（入站）
)

if /i "%BOOKSYNC_NO_SHORTCUT%"=="1" goto no_shortcut
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make_shortcuts.ps1" -Root "%ROOT%"
if errorlevel 1 (
  echo       快捷方式没建成，不影响使用：手动双击 deploy\启动BookSync.bat 也一样。
) else (
  echo       桌面已有「BookSync 启动」，开机也会自动启动
)
:no_shortcut

echo.
echo ============================================
echo   装好了。
echo.
echo   现在双击桌面上的 BookSync 图标启动；
echo   窗口里会打印两个地址：
echo      管理端  http://localhost:8000
echo      手机端  http://电脑IP:8000/m.html
echo.
echo   手机要先连同一个 WiFi，打不开见 docs\部署教程.md
echo.
echo   数据都在 data\runtime（重装/更新不会动它），
echo   收工备份就拷这个文件夹里的 booksync.db。
echo ============================================
echo.
pause
