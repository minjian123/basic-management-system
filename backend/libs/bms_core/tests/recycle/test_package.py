"""回收站域包出口与符号一致性（Kiwi 3026）。

为什么钉住：其他服务 / 产品复用回收站时只经本包登记自己的表规格并构造引擎——包出口漏导出会让各服务
改按子模块路径硬连，规格登记点就分散成多份，护栏（`validate_recycle_specs`）也就无从统一调用。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3026)

_EXPECTED_EXPORTS = (
    "RECYCLE_TABLES",
    "RecycleCascade",
    "RecycleDetail",
    "RecycleEngine",
    "RecycleField",
    "RecycleModule",
    "RecyclePageRow",
    "RecyclePurgeOutcome",
    "RecycleRestoreOutcome",
    "RecycleTableInfo",
    "RecycleTableSpec",
    "model_for_table",
    "recycle_spec_of",
    "recycle_table_specs",
    "register_recycle_tables",
    "reset_recycle_tables",
    "validate_recycle_specs",
    "visible_recycle_specs",
)


class TestRecyclePackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且每个符号都能取到。"""
        package = importlib.import_module("bms_core.recycle")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_submodules_are_importable(self) -> None:
        """三个子模块按包路径可导入（规格 / 登记 / 引擎）。"""
        for name in ("spec", "registry", "engine"):
            module = importlib.import_module(f"bms_core.recycle.{name}")

            assert module.__name__ == f"bms_core.recycle.{name}"

    def test_package_docstring_mentions_reuse(self) -> None:
        """包说明点明可被其他服务 / 产品复用（装载期登记自己的表规格）。"""
        package = importlib.import_module("bms_core.recycle")

        assert package.__doc__ is not None
        assert "登记自己的表规格" in package.__doc__
