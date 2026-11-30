"""图标包出口（Kiwi 2956）。

为什么钉住：包根只写域说明、不另起导出面；`base` / `null` 两个子模块必须都能导入——
`[icon_registry]` 段的装配依赖它们，导入失败只能在服务启动期暴露。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import icon
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2956)


class TestIconPackageExports(UnitCase):
    """包出口：只留域说明，契约子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`，只留域说明。"""
        assert icon.__doc__ is not None
        assert "图标" in icon.__doc__
        assert not getattr(icon, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约与占位实现两个子模块都可导入。"""
        for name in ("base", "null"):
            module = importlib.import_module(f"bms_core.icon.{name}")

            assert module.__name__ == f"bms_core.icon.{name}"
