"""偏好包出口（Kiwi 2974）。

为什么钉住：包根只写域说明、不另起导出面；五个子模块必须都能导入——
`[preference]` 段装配、路由侧规则校验与仓储 / SQL 实现分散在四个子模块，
任何一个导入失败都只会拖到首个请求才暴露。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import preference
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2974)


class TestPreferencePackageExports(UnitCase):
    """包出口：只留域说明，五个子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`，只留域说明。"""
        assert preference.__doc__ is not None
        assert "偏好" in preference.__doc__
        assert not getattr(preference, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约 / 占位 / 规则 / 仓储 / SQL 实现五个子模块都可导入。"""
        for name in ("base", "null", "rules", "repository", "sql"):
            module = importlib.import_module(f"bms_core.preference.{name}")

            assert module.__name__ == f"bms_core.preference.{name}"
