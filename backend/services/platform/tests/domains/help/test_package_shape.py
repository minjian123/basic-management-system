"""帮助域包形状（Kiwi 3119）：五个初始化包与十一个模块可导入。"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3119)

_PACKAGE = "bms_platform.domains.help"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.cli",
    f"{_PACKAGE}.constants",
    f"{_PACKAGE}.package_spec",
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.targets",
    f"{_PACKAGE}.api.deps",
    f"{_PACKAGE}.api.manage",
    f"{_PACKAGE}.api.packages",
    f"{_PACKAGE}.api.reader",
    f"{_PACKAGE}.repositories.content",
    f"{_PACKAGE}.repositories.maintenance",
    f"{_PACKAGE}.schemas.article",
    f"{_PACKAGE}.schemas.category",
    f"{_PACKAGE}.schemas.feedback",
    f"{_PACKAGE}.schemas.package",
    f"{_PACKAGE}.schemas.reader",
    f"{_PACKAGE}.schemas.statistics",
    f"{_PACKAGE}.services.maintenance",
    f"{_PACKAGE}.services.package",
    f"{_PACKAGE}.services.package_admin",
    f"{_PACKAGE}.services.reader",
    f"{_PACKAGE}.services.resolver",
    f"{_PACKAGE}.services.statistics",
)


class TestHelpPackageShape(PlatformUnitCase):
    """包与模块均可导入（初始化包的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """五个包（域根与四个分层子包）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """二十三个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_every_module_declares_all(self) -> None:
        """除域出口外每个模块都声明 `__all__`（导出面显式，避免 `import *` 漂移）。"""
        for name in _MODULES:
            module = importlib.import_module(name)
            if name.endswith(".public"):
                assert not hasattr(module, "__all__")
                continue

            assert module.__all__, f"{name} 未声明 __all__"
            for symbol in module.__all__:
                assert hasattr(module, symbol), f"{name} 的 __all__ 含未定义符号 {symbol}"
