"""工作台默认模板种子 CLI 薄壳（实现归 `bms_core.tenant.seed.dashboard`；16-1 第三批拆分）。

口径同 `ops/seed_config.py`：`ops/` 属运维通道，本脚本只做入口转发。内置卡与英文文案已迁
数据文件（`seed-dashboard` 走通用执行器），本脚本只保留「平台默认模板」这一派生种子。
**统一编排**请用 `python -m ops.seed_platform`。
"""

from typing import Any

from bms_core.tenant.seed.dashboard import (
    seed_dashboard_template_entry,
)

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

__all__ = ["seed_dashboard_template_entry"]


def __getattr__(name: str) -> Any:
    """把未显式导入的属性转发到基座实现模块（供测试 monkeypatch）。

    Args:
        name: 属性名。

    Returns:
        Any: 基座模块中的同名属性。
    """
    from bms_core.tenant.seed import dashboard as _impl

    return getattr(_impl, name)
