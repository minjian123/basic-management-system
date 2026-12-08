@echo off
chcp 65001 >nul
title 远程唤醒本地模型机 mjw
rem 双击入口：调用 wake_mjw.py（仓库根目录执行，脚本在 scripts\tools\ssh\ 下向上三级）
cd /d "%~dp0..\..\.."
python "scripts\tools\ssh\wake_mjw.py"
pause
