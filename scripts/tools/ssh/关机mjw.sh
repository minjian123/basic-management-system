#!/usr/bin/env bash
# 远程关机本地模型机 mjw —— Linux 入口脚本
# 对应 Windows 版双击入口 关机mjw.bat；终端/桌面 .desktop 均可调用
# 用法: ./关机mjw.sh            （显示目标并输入 y 二次确认后执行；破坏性操作）
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../../.." || exit 1   # 跳到仓库根目录
exec python3 scripts/tools/ssh/shutdown_mjw.py "$@"
