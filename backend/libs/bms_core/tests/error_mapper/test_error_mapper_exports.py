"""错误码覆盖包出口（Kiwi 2968）。

为什么钉住：包根只写域说明、不另起导出面；`base` / `null` 两个子模块必须都能导入——
错误响应渲染单点在启动期就引用 `apply_error_mapper`，导入失败等于整个错误路径不可用。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import error_mapper
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2968)


class TestErrorMapperPackageExports(UnitCase):
    """包出口：只留域说明，契约子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`，只留域说明。"""
        assert error_mapper.__doc__ is not None
        assert "错误码" in error_mapper.__doc__
        assert not getattr(error_mapper, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约与占位实现两个子模块都可导入。"""
        for name in ("base", "null"):
            module = importlib.import_module(f"bms_core.error_mapper.{name}")

            assert module.__name__ == f"bms_core.error_mapper.{name}"
