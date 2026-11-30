"""发件箱包出口（Kiwi 2943）。

为什么钉住：包根只写域说明、不另起导出面；五个子模块（契约 / SQL 存储 / 轮询投递器 / 消费幂等 / 占位实现）
必须都能导入——`notification.request` 会在导入期间接依赖 `outbox.store`，导入失败等于通知请求链断掉。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import outbox
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2943)


class TestOutboxPackageExports(UnitCase):
    """包出口：只留域说明，五个子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`。"""
        assert outbox.__doc__ is not None
        assert "发件箱" in outbox.__doc__
        assert not getattr(outbox, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """五个子模块全部可导入。"""
        for name in ("base", "consumed", "dispatcher", "null", "store"):
            module = importlib.import_module(f"bms_core.outbox.{name}")

            assert module.__name__ == f"bms_core.outbox.{name}"
