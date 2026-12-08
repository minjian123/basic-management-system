@echo off
chcp 65001 >nul
title 远程让本地模型机 mjw 进入睡眠
rem 双击入口：调用 sleep_mjw.py（SSH 走公钥免密，mjw 为 sudo 免密）
cd /d "%~dp0..\..\.."
python "scripts\tools\ssh\sleep_mjw.py"
pause
