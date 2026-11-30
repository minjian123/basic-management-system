"""统一数据源泛化层包出口（Kiwi 3050）。

为什么钉住：数据权限左列与通用页面取数只经本包取用登记与三层接口——包出口漏导出会让调用方
改按子模块路径硬连，登记口径就从「一处登记」退化成各调用点自拼。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3050)

_EXPECTED_EXPORTS = (
    "DATA_SOURCE_CACHE_DOMAIN",
    "DATA_SOURCE_CATALOG",
    "DATA_SOURCE_KEY_PATTERN",
    "DATA_SOURCE_KIND_DICT",
    "DATA_SOURCE_KIND_FORM",
    "DATA_SOURCE_KIND_QUOTA",
    "BaseDictDataSource",
    "BaseFormDataSource",
    "BaseGenericDataSource",
    "DataSourceItem",
    "DataSourceKey",
    "DataSourceOrigin",
    "DataSourceRecord",
    "DataSourceRegistry",
    "DataSourceStatus",
    "DataSourceStrategy",
    "data_source_records_view",
    "merge_data_source_records",
    "platform_data_source_keys",
    "register_data_source_records",
)

_SUBMODULES = ("base", "keys", "registry")


class TestDatasourcePackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且符号可取。"""
        package = importlib.import_module("bms_core.datasource")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_submodules_are_importable(self) -> None:
        """三个子模块按包路径可导入。"""
        for name in _SUBMODULES:
            module = importlib.import_module(f"bms_core.datasource.{name}")

            assert module.__name__ == f"bms_core.datasource.{name}"

    def test_package_docstring_mentions_layer(self) -> None:
        """包说明点明「登记表 + 通用数据接口三层」。"""
        package = importlib.import_module("bms_core.datasource")

        assert package.__doc__ is not None
        assert "登记表" in package.__doc__
