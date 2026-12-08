#!/usr/bin/env bash
# 历史路径转发（兼容层）：mjw 于 2026-12-08 换成 Ubuntu，电源控制已改走 SSH（scripts/tools/ssh/）。
# 保留本文件只为兼容 mjpc 桌面 / bms-tools.sh 上仍指向本路径的「关机mjw」入口；入口更新后可删除。
set -euo pipefail
exec bash "$(dirname "$(readlink -f "$0")")/../ssh/关机mjw.sh" "$@"
