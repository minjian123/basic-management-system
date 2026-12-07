#!/usr/bin/env bash
# mjbk_cpu_profile.sh — mjbk CPU 三档调频的薄包装
# （转调同目录 mjbk_cpu_profile.py 单一实现；逻辑与口径见该 .py 头部注释）。
#
# 部署：本文件与 mjbk_cpu_profile.py 必须**拷贝到同一目录**——mjbk 上
# /etc/systemd/system/mjbk-cpu-profile.service 的 ExecStart=/usr/local/bin/mjbk_cpu_profile.sh default。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$HERE/mjbk_cpu_profile.py"

if [ ! -f "$PY" ]; then
    echo "[mjbk_cpu_profile] 缺同名实现文件：$PY（部署时须与 mjbk_cpu_profile.sh 一起拷到同一目录）。" >&2
    exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "[mjbk_cpu_profile] 未找到 python3，请先安装 Python 3。" >&2
    exit 2
fi

exec python3 "$PY" "$@"
