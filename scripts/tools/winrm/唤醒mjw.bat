@echo off
chcp 65001 >nul
rem 历史路径转发（兼容层）：mjw 已换成 Ubuntu，电源控制改走 scripts\tools\ssh\
call "%~dp0..\ssh\唤醒mjw.bat" %*
