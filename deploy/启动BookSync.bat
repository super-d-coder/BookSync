@echo off
rem ---------------------------------------------------------------
rem  BookSync launcher.
rem  Keep this file ASCII-only: it switches the console to UTF-8 so
rem  that main.py (which writes UTF-8) shows Chinese correctly.
rem  Chinese text in THIS file would be garbled after chcp 65001.
rem ---------------------------------------------------------------
chcp 65001 >nul
title BookSync
cd /d "%~dp0.."

if not exist "main.py" (
  echo [ERROR] This bat must stay in the project's deploy folder.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] BookSync is not installed yet.
  echo         Run deploy\install first.
  pause
  exit /b 1
)

".venv\Scripts\python.exe" main.py %*

echo.
echo BookSync stopped. Press any key to close this window.
pause >nul
