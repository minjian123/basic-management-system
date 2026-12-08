#!/usr/bin/env bash
# 切换 mjw 上 Strata 推理服务的上下文档位（128k / 256k / 512k / 800k）—— Linux 入口脚本
# 对应 Windows 版双击入口 切换上下文.bat；终端可直接调用
# 用法: ./切换上下文.sh 256k        （凭据读 deploy/.env 的 MJW_IP / MJW_SSH_USER）
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../../.." || exit 1   # 跳到仓库根目录
exec python3 scripts/tools/strata/切换上下文.py "$@"
