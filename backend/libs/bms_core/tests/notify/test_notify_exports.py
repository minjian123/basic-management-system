"""通知渠道包出口（Kiwi 2933）。

为什么钉住：包根只写域说明、不另起导出面；但三个子模块（契约 / 跨服务实现 / 占位实现）必须都能导入——
跨服务实现导入失败会让 `provider = "http"` 的装配在启动期才暴露，而不是在测试期。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import notify
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2933)


class TestNotifyPackageExports(UnitCase):
    """包出口：只留域说明，子模块可逐一导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`。"""
        assert notify.__doc__ is not None
        assert "通知" in notify.__doc__
        assert not getattr(notify, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约 / 跨服务实现 / 占位实现都可导入。"""
        for name in ("base", "http", "null"):
            module = importlib.import_module(f"bms_core.notify.{name}")

            assert module.__name__ == f"bms_core.notify.{name}"
