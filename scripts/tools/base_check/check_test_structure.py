#!/usr/bin/env python3
"""测试结构静态护栏（薄包装）：实现在 engkit `base test-structure`。

判定逻辑与规则数据均在 engkit（规则数据落本仓 `engkit.toml` 的 `[rules.test_structure]`），
本脚本只做参数转发与退出码透传，**不含任何推导逻辑**（《AI开发规范》「重命令不重跑」）。

判据（测试基类体系，见《测试规范》14.4 与《测试基类体系说明》）：

- 用例必须是继承基类的类方法（禁模块级 `test_*` 裸函数）；
- 用例文件不得声明 pytest 夹具（业务资源只在基类）；
- `asyncSetUp` / `asyncTearDown` 全仓只有一份（根系）；
- 驱动夹具 `case_lifecycle` 全仓只有一份（基座插件）；
- 用例类必须接入继承链；服务用例不得直连能力层。

用法::

    python3 scripts/tools/base_check/check_test_structure.py [仓库根] [--self-test]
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
    args = ["base", "test-structure", "--config", config_path()]
    if root:
        args.extend(["--root", root])
    args.extend(kept)
    return forward(args)


if __name__ == "__main__":
    sys.exit(main())
