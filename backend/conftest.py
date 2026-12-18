"""后端工程根 pytest 入口：只保留**会话入口守卫**，不声明任何夹具。

为什么这里只剩一个钩子：测试资源（库 / 应用 / 身份 / 参数）一律由测试基类持有、由
`bms_core.testing.plugin` 的唯一驱动夹具递送（《测试规范》14.4 与《测试基类体系说明》）；
`conftest.py` 再声明夹具就会重新长出入口，故结构护栏（`base test-structure`）禁止本文件出现夹具。

共享库准备集不在根 conftest 登记：测试库由全局初始化通道 `tests_support.system_init` 按生产库
拓扑统一准备（结构类用例走受控一次性库 `tests_support.init_channel`），准备集实现由
`tests_support.shared_db` 与基座 `bms_core.testing.shared_db` 提供，不再需要「根 conftest 提供
同名夹具」这一层转发。

口径见《[AI开发规范]「覆盖率要求」》与 `bms_core.testing.coverage_guard`。
"""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """覆盖率入口守卫（工程根最早执行）：`pytest --cov` 或换落点立即退出（code=2）。

    本仓**禁止手工采集覆盖率**：门禁只认 `[coverage].data_file`（engkit 采集）。
    走错入口不报错会让「假缺口」反复误导排障，故在跑用例前直接终止；查缺口的唯一出口是
    `scripts/tools/preflight/coverage_report.py`（`--module` 模块级 / `--changed` 改动行）。

    Args:
        config: pytest 配置对象。
    """
    from bms_core.testing.coverage_guard import assert_entrypoint

    assert_entrypoint(config)
