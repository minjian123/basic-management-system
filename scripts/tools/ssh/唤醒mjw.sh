#!/usr/bin/env bash
# 远程唤醒本地模型机 mjw（WOL，等待 SSH 22 就绪）—— Linux 入口脚本
# 对应 Windows 版双击入口 唤醒mjw.bat；终端/桌面 .desktop 均可调用
# 用法: ./唤醒mjw.sh [--timeout <秒>]   （凭据读 deploy/.env 的 MJW_IP / MJW_WOL_MAC）
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../../.." || exit 1   # 跳到仓库根目录
exec python3 scripts/tools/ssh/wake_mjw.py "$@"
