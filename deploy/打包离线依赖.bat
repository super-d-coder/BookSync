@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title BookSync 打包离线依赖
cd /d "%~dp0.."

echo ============================================
echo   打包离线依赖（在**有网**的电脑上跑）
echo ============================================
echo.
echo 目标电脑装的是哪个 Python？离线包必须版本一致。
echo   1 = Python 3.11
echo   2 = Python 3.12   ^(推荐^)
echo   3 = Python 3.13
echo.
set "CHOICE="
set /p CHOICE=输入 1 / 2 / 3 后回车（直接回车=2）：
if "%CHOICE%"=="" set "CHOICE=2"
set "PV="
if "%CHOICE%"=="1" set "PV=3.11"
if "%CHOICE%"=="2" set "PV=3.12"
if "%CHOICE%"=="3" set "PV=3.13"
if not defined PV (
  echo   [错误] 只能输 1 / 2 / 3。
  pause
  exit /b 1
)
echo   目标 Python：%PV%
echo.

set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo   [错误] 这台电脑也没装 Python，没法打包。
  pause
  exit /b 1
)

if not exist "deploy\wheels" mkdir "deploy\wheels"

echo 正在下载 wheel 到 deploy\wheels（约 150MB，几分钟）...
echo.
%PY% -m pip download -r requirements-deploy.txt -d "deploy\wheels" ^
  --only-binary=:all: --platform win_amd64 --python-version %PV% --implementation cp
if errorlevel 1 (
  echo.
  echo   [失败] 有包没有现成的 wheel，离线包打不成。
  echo   两个选择：
  echo     1. 换一个 Python 版本（3.11 / 3.12 / 3.13 再试一次）
  echo     2. 放弃离线包，让目标电脑联网装：
  echo        双击 deploy\一键安装.bat，它发现没有 wheels 会自动联网装
  echo.
  pause
  exit /b 1
)

echo.
echo   打好了：deploy\wheels
dir /b "deploy\wheels\*.whl" | find /c /v "" > "%TEMP%\bs_wheel_count.txt"
set /p N=<"%TEMP%\bs_wheel_count.txt"
echo   共 %N% 个文件，约 150MB
echo.
echo   把这个文件夹和项目一起拷到 U 盘即可。目标电脑不用联网。
echo.
pause
