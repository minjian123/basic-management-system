"""回收站包形状（Kiwi 3282）：四个初始化包与七个逻辑模块可导入。"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3282)

_PACKAGE = "bms_platform.domains.recycle"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.api.recycle",
    f"{_PACKAGE}.schemas.recycle",
    f"{_PACKAGE}.services.purge",
    f"{_PACKAGE}.services.query",
    f"{_PACKAGE}.services.restore",
)


class TestRecyclePackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """四个包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """七个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_subpackages_are_documented_placeholders(self) -> None:
        """三个子包只留域说明，不定义函数 / 类。"""
        for name in _PACKAGES[1:]:
            module = importlib.import_module(name)
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]

            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"
