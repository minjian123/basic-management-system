"""扩展点域包出口与符号一致性（Kiwi 3032）。

为什么钉住：产品仓只经本包声明「需要哪些扩展点」——包出口漏导出会让产品改按子模块路径硬连，
声明口径就从「一处校验」退化成各产品各自拼写。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3032)

_EXPECTED_EXPORTS = (
    "AUDIT_EXTENSION_KEY",
    "DEFAULT_EXTENSION_ORDER",
    "ERROR_MAPPING_KEY",
    "EXTENSION_POINT_KEYS",
    "EXTENSION_REQUIREMENT_NAME_RE",
    "MAX_EXTENSION_ORDER",
    "MIN_EXTENSION_ORDER",
    "QUOTA_PROJECTION_KEY",
    "RESOURCE_ACL_KEY",
    "SCOPE_RULE_KEY",
    "ExtensionRequirement",
    "requirements_by_key",
    "verify_extension_requirements",
)


class TestExtensionPackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且每个符号都能取到。"""
        package = importlib.import_module("bms_core.extension")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_base_module_is_importable(self) -> None:
        """实现模块按包路径可导入。"""
        module = importlib.import_module("bms_core.extension.base")

        assert module.__name__ == "bms_core.extension.base"

    def test_package_docstring_mentions_purpose(self) -> None:
        """包说明点明「产品声明扩展点需求、基座核对」。"""
        package = importlib.import_module("bms_core.extension")

        assert package.__doc__ is not None
        assert "扩展点" in package.__doc__
