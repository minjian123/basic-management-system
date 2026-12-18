#!/usr/bin/env python3
"""测试运行模型边界静态护栏（薄包装）：实现在 engkit `base test-system`。

判定逻辑与规则数据均在 engkit（规则数据落本仓 `engkit.toml` 的 `[rules.test_system]`），
本脚本只做参数转发与退出码透传，**不含任何推导逻辑**（《AI开发规范》「重命令不重跑」）。

判据（15_07）：

- S1 旧装配 / 旧夹具 / 旧排障开关残留全仓硬禁、零豁免；
- S2 系统档替身与本地全局复位在系统档 HTTP 方法、系统档宿主 / 基座模块与测试模块顶层禁止，
  局部单元 / 组件直调方法天然放行，替身定义模块进白名单。

用法::

    python3 scripts/tools/base_check/check_test_system.py [仓库根] [--self-test]
        [--files-from <清单>]

退出码：0 通过 / 1 存在问题 / 2 规则未登记或登记源缺失。
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_PREFLIGHT_DIR = _SCRIPT_DIR.parent / "preflight"
for _entry in (_SCRIPT_DIR, _PREFLIGHT_DIR):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from engkit_boot import config_path, forward, pop_root  # noqa: E402

_VALUE_OPTIONS = ("--files-from",)


def main() -> int:
    """入口。

    Returns:
        int: 退出码（engkit 透传）。
    """
    kept, root = pop_root(sys.argv[1:], _VALUE_OPTIONS)
    args = ["base", "test-system", "--config", config_path()]
    if root:
        args.extend(["--root", root])
    args.extend(kept)
    return forward(args)


if __name__ == "__main__":
    sys.exit(main())
