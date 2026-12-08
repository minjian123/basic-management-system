@echo off
chcp 65001 >nul
title 切换 mjw 上 Strata 服务的上下文档位
rem 用法：双击后按提示输入档位；或在命令行执行 切换上下文.bat 256k
cd /d "%~dp0..\..\.."
if "%~1"=="" (
  set /p TIER=输入上下文档位（128k / 256k / 512k / 800k）:
) else (
  set TIER=%~1
)
python "scripts\tools\strata\切换上下文.py" %TIER%
pause
