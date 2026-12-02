"""作业中心包形状（Kiwi 3260）：四个初始化包与九个逻辑模块可导入。

本域四个子包（`api` / `repositories` / `schemas` / `services`）的 `__init__.py` 只有一行域说明，
没有任何导出面；域根 `__init__.py` 同理。两类都要能导入，否则按层同构的选测会漏掉它们
（导入期错误要等真跑到该文件才暴露）。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3260)

_PACKAGE = "bms_platform.domains.job"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.api.internal_job",
    f"{_PACKAGE}.api.job",
    f"{_PACKAGE}.repositories.job",
    f"{_PACKAGE}.schemas.job",
    f"{_PACKAGE}.services.bootstrap",
    f"{_PACKAGE}.services.catalog",
    f"{_PACKAGE}.services.monitor",
)


class TestJobPackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """五个包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """九个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_subpackages_are_empty_placeholders(self) -> None:
        """四个子包不声明导出面、不定义函数 / 类（只有域说明）。"""
        for name in _PACKAGES[1:]:
            module = importlib.import_module(name)

            assert not hasattr(module, "__all__"), f"{name} 不应声明导出面"
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]
            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"
