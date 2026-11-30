"""字段类型域包出口与符号一致性（Kiwi 3014）。

为什么钉住：字段类型注册表是「自建字段能不能建、值能不能存」的唯一查表入口，包出口漏导出会让消费方改按
子模块路径硬连；占位实现不在包出口暴露，是为了让「占位只经配置选择」这条口径不被误用。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3014)


class TestFieldTypePackage(UnitCase):
    """包级出口：子模块可导入与符号齐全。"""

    def test_submodules_are_importable(self) -> None:
        """四个子模块按包路径可导入（契约 / 内建实现 / 四库映射 / 占位）。"""
        for name in ("base", "local", "mapping", "null"):
            module = importlib.import_module(f"bms_core.fieldtype.{name}")

            assert module.__name__ == f"bms_core.fieldtype.{name}"

    def test_public_symbols_are_reachable(self) -> None:
        """契约与内建实现的公共符号经包路径可取。"""
        base = importlib.import_module("bms_core.fieldtype.base")
        local = importlib.import_module("bms_core.fieldtype.local")

        assert base.BaseFieldType is not None
        assert base.BaseFieldTypeRegistry is not None
        assert local.LocalFieldTypeRegistry is not None
        assert local.SimpleFieldType is not None

    def test_null_impl_is_not_exported_from_package(self) -> None:
        """占位实现只落专属 null 模块，包出口不导出（避免误当生产默认）。"""
        package = importlib.import_module("bms_core.fieldtype")

        assert not hasattr(package, "NullFieldTypeRegistry")
