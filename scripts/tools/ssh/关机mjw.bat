@echo off
chcp 65001 >nul
title 远程关机本地模型机 mjw
rem 双击入口：调用 shutdown_mjw.py（SSH 走公钥免密，mjw 为 sudo 免密；破坏性操作）
cd /d "%~dp0..\..\.."
python "scripts\tools\ssh\shutdown_mjw.py"
pause
