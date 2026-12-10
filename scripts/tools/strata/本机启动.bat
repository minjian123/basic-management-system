@echo off
chcp 65001 >nul
title 本机 Strata 推理服务（Qwen4-35B-A3B）
rem 薄包装：逻辑全在同目录 本机启动.py（仓内约定：Python 单一实现 + 薄包装）。
rem 用法：双击后输入档位；或带参数执行 本机启动.bat 256k / 512k / 1m / --stop
cd /d "%~dp0..\..\.."
if "%~1"=="" (
  set /p TIER=输入上下文档位（256k 日常 / 512k 长文档 / 1m 整库 / stop 停止）:
) else (
  set TIER=%~1
)
if /i "%TIER%"=="stop" set TIER=--stop
where python3 >nul 2>nul
if errorlevel 1 (
  python "scripts\tools\strata\本机启动.py" %TIER% %2 %3 %4 %5
) else (
  python3 "scripts\tools\strata\本机启动.py" %TIER% %2 %3 %4 %5
)
echo.
pause
