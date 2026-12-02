"""国际化域包形状（Kiwi 3223）：两个初始化包与八个模块可导入。

本域只有域根与 `api` 是常规包（带 `__init__.py`）；`repositories` / `schemas` / `services` 是**隐式命名空间包**。
两类都要能导入，否则按层同构的选测会漏（第 71 批开批实测：i18n 子包确实没有 `__init__.py`）。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3223)

_PACKAGE = "bms_platform.domains.i18n"
_PACKAGES = (_PACKAGE, f"{_PACKAGE}.api")
_NAMESPACE_PACKAGES = (
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.api.locales",
    f"{_PACKAGE}.api.messages",
    f"{_PACKAGE}.repositories.locale",
    f"{_PACKAGE}.repositories.message",
    f"{_PACKAGE}.schemas.i18n",
    f"{_PACKAGE}.services.locale",
    f"{_PACKAGE}.services.message",
)


class TestI18nPackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """两个常规包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_namespace_subpackages_importable(self) -> None:
        """三个分层子包是隐式命名空间包（无 `__init__.py`），同样可导入。"""
        for name in _NAMESPACE_PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """八个逻辑模块逐个可导入且模块名一致。"""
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

        assert declared >= 2
