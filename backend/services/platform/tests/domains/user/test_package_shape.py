"""user 域包形状（Kiwi 3117）：五个初始化文件可导入 / 域出口与导出面一致。"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3117)

_PACKAGE = "bms_platform.domains.user"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.exports",
    f"{_PACKAGE}.imports",
    f"{_PACKAGE}.public",
)


class TestUserPackageShape(PlatformUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """五个包（域根与四个分层子包）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """导出 / 导入定义与公共出口三个顶层模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_public_exports_all_symbols(self) -> None:
        """域出口的 `__all__` 全部可解析（导入面完整）。"""
        public = importlib.import_module(f"{_PACKAGE}.public")

        assert public.__all__
        for name in public.__all__:
            assert getattr(public, name, None) is not None
