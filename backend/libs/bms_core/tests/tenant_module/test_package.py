"""租户模块门禁域包出口（Kiwi 3045）。

为什么钉住：主链路（`require_permission`）经包出口取门禁——包出口漏导出会让调用方改按子模块
路径硬连，装配期的「按配置选实现」就退化成各调用点自选。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3045)

_EXPECTED_EXPORTS = ("BaseTenantModuleGate", "get_tenant_module_gate")

_SUBMODULES = ("base", "null", "quota", "remote")


class TestTenantModulePackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且符号可取。"""
        package = importlib.import_module("bms_core.tenant_module")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_submodules_are_importable(self) -> None:
        """四个子模块按包路径可导入。"""
        for name in _SUBMODULES:
            module = importlib.import_module(f"bms_core.tenant_module.{name}")

            assert module.__name__ == f"bms_core.tenant_module.{name}"

    def test_package_has_domain_docstring(self) -> None:
        """包说明点明能力域与实现分工。"""
        package = importlib.import_module("bms_core.tenant_module")

        assert package.__doc__ is not None
        assert "租户模块门禁" in package.__doc__
