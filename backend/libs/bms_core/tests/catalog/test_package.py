"""服务目录快照读出包出口（Kiwi 3061）。

为什么钉住：启动接库校验与目录健康探针都经本包取快照——包出口漏导出会让调用方改按子模块路径
硬连，契约路径（唯一权威出口）就出现第二份定义。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3061)

_EXPECTED_EXPORTS = ("CATALOG_SERVICE_KEY", "CATALOG_SNAPSHOT_PATH", "fetch_catalog_snapshot")


class TestCatalogPackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且符号可取。"""
        package = importlib.import_module("bms_core.catalog")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_base_module_is_importable(self) -> None:
        """实现模块按包路径可导入。"""
        module = importlib.import_module("bms_core.catalog.base")

        assert module.__name__ == "bms_core.catalog.base"

    def test_package_docstring_mentions_snapshot(self) -> None:
        """包说明点明「服务目录快照读出」。"""
        package = importlib.import_module("bms_core.catalog")

        assert package.__doc__ is not None
        assert "服务目录快照" in package.__doc__
