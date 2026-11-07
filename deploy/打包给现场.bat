@echo off
chcp 936 >nul
setlocal
title BookSync 打包给现场
cd /d "%~dp0.."
set "ROOT=%CD%"

echo ============================================
echo   打包给现场（在开发机上跑）
echo   生成一个干净的文件夹，直接拷 U 盘
echo ============================================
echo.

set "DST=%~1"
if "%DST%"=="" set "DST=D:\BookSync-交付"

echo   目标文件夹：%DST%
echo.
echo   会带：代码 + 模型 + 馆方表 + 离线依赖 + 教程
echo   不带：_archive、data\book、data\truth、data\runtime、.git
echo.
echo   如果目标文件夹已经存在，同名文件会被覆盖（data 目录不在里面，不会有事）。
echo.
pause

if exist "%DST%\main.py" (
  echo   注意：%DST% 里已经有一份程序，会覆盖更新。
  echo.
)

if not exist "%DST%" mkdir "%DST%"

echo [1/4] 代码 ...
robocopy "booksync" "%DST%\booksync" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed

echo [2/4] 模型 + 馆方表 + 工具 ...
robocopy "weights" "%DST%\weights" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed
robocopy "data\reference" "%DST%\data\reference" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed
robocopy "tools" "%DST%\tools" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed

echo [3/4] 部署脚本 + 离线依赖 ...
robocopy "deploy" "%DST%\deploy" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed

echo [4/4] 说明文档 + 入口 ...
robocopy "docs" "%DST%\docs" /E /XD archive /XF *.py /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto failed
copy /y "main.py" "%DST%\" >nul
copy /y "requirements.txt" "%DST%\" >nul
copy /y "requirements-deploy.txt" "%DST%\" >nul
copy /y "setup.bat" "%DST%\" >nul
copy /y "HANDOFF.md" "%DST%\" >nul

echo.
echo ============================================
echo   打包完成：%DST%
echo.
echo   拷到 U 盘前，再确认两件事：
echo     1. 把 Python 3.12 安装包（python-3.12.x-amd64.exe）
echo        也放到 U 盘根目录 —— 目标电脑没网时要用
echo     2. deploy\wheels 必须在（这是离线依赖，153MB）
echo.
echo   到现场后照 docs\部署教程.md 第 1 步往下做。
echo ============================================
echo.
pause
exit /b 0

:failed
echo.
echo   [失败] 有文件没拷过去（目标盘满了？路径没权限？）
echo   看上面 robocopy 的退出码，>=8 表示出错。
echo.
pause
exit /b 1
