"""菜单表单域包形状（Kiwi 3290）：五个包与十二个逻辑模块可导入。

本域五个包全部带 `__init__.py`（根 / `api` / `repositories` / `schemas` / `services`），子包声明只放
一行占位 docstring——**不承载运行期逻辑**，按层同构的选测若漏掉它们，导入期错误要等真跑才暴露。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3290)

_PACKAGE = "bms_platform.domains.menu_form"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.api.form_key",
    f"{_PACKAGE}.api.help",
    f"{_PACKAGE}.api.menu",
    f"{_PACKAGE}.repositories.menu",
    f"{_PACKAGE}.schemas.coverage",
    f"{_PACKAGE}.schemas.help",
    f"{_PACKAGE}.schemas.menu",
    f"{_PACKAGE}.services.help_context",
    f"{_PACKAGE}.services.help_coverage",
    f"{_PACKAGE}.services.menu",
    f"{_PACKAGE}.services.my_menu",
)


class TestMenuFormPackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """五个包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """十二个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_declared_all_symbols_exist(self) -> None:
        """声明了 `__all__` 的模块，其导出的每个符号都真实存在。"""
        declared = 0
        for name in _MODULES:
            module = importlib.import_module(name)
            symbols = getattr(module, "__all__", None)
            if symbols is None:
                continue
            declared += 1
            for symbol in symbols:
                assert hasattr(module, symbol), f"{name} 的 __all__ 含未定义符号 {symbol}"

        assert declared >= 3

    async def test_subpackages_are_placeholders(self) -> None:
        """子包只放一行占位 docstring：不声明导出面、不定义任何函数 / 类。

        只判「本模块自己定义的对象」：子模块被导入后会自动挂成包的属性（`api.form_key` 等），
        那不是包自己导出的符号。
        """
        for name in _PACKAGES[1:]:
            module = importlib.import_module(name)

            assert not hasattr(module, "__all__"), f"{name} 不应声明导出面"
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]
            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"
