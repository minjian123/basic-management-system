"""全局检索包出口（Kiwi 2953）。

为什么钉住：包根只写域说明、不另起导出面；`base` / `null` 两个子模块必须都能导入——
`[global_search]` / `[audit_search]` / `[file_content_search]` 三段装配依赖它们。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import globalsearch
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2953)


class TestGlobalSearchPackageExports(UnitCase):
    """包出口：只留域说明，契约子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`，只留域说明。"""
        assert globalsearch.__doc__ is not None
        assert "检索" in globalsearch.__doc__
        assert not getattr(globalsearch, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约与占位实现两个子模块都可导入。"""
        for name in ("base", "null"):
            module = importlib.import_module(f"bms_core.globalsearch.{name}")

            assert module.__name__ == f"bms_core.globalsearch.{name}"
