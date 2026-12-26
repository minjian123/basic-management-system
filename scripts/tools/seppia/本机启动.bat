@echo off
chcp 65001 >nul
title 本机 Seppia 推理服务（Qwen4-35B-A3B / Heretic-v3）
rem 薄包装：逻辑全在同目录 本机启动.py（仓内约定：Python 单一实现 + 薄包装）。
rem 用法：双击后按提示输入档位（回车=heretic-512k）；或带参数执行 本机启动.bat heretic-512k / heretic-1m / 1m / 512k / 256k / --stop
rem 本文件按 .gitattributes 为 CRLF：cmd 遇到裸 LF 的多行块会解析失败（行首字符被吃掉）。
cd /d "%~dp0..\..\.."
set "TIER=%~1"
if not defined TIER goto ask
goto pick
:ask
set /p TIER=输入上下文档位（回车=heretic-512k 去审查 512K / heretic-1m 去审查 1M / 1m / 512k / 256k / stop 停止）[默认 heretic-512k]:
if not defined TIER set TIER=heretic-512k
:pick
if /i "%TIER%"=="stop" set TIER=--stop
where python3 >nul 2>nul
if errorlevel 1 goto fallback
python3 "scripts\tools\seppia\本机启动.py" %TIER% %2 %3 %4 %5
goto done
:fallback
python "scripts\tools\seppia\本机启动.py" %TIER% %2 %3 %4 %5
:done
echo.
pause
