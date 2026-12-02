"""权限元数据域包形状（Kiwi 3200）：七个初始化包与十四个模块可导入。

初始化包（域根与六个分层 / 子域包）只承载包声明，业务用例不触达；单服务跑覆盖率时整模块计为未覆盖，
故以导入护栏覆盖（口径见《AI开发规范》「覆盖率要求」节：纯声明模块用可导入 / 可解析护栏用例）。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3200)

_PACKAGE = "bms_platform.domains.permission_meta"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.icon",
    f"{_PACKAGE}.permission",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.api.icon",
    f"{_PACKAGE}.api.permission_meta",
    f"{_PACKAGE}.api.permission",
    f"{_PACKAGE}.icon.registry",
    f"{_PACKAGE}.permission.checker",
    f"{_PACKAGE}.permission.metadata",
    f"{_PACKAGE}.permission.source",
    f"{_PACKAGE}.repositories.business",
    f"{_PACKAGE}.repositories.icon",
    f"{_PACKAGE}.schemas.permission_meta",
    f"{_PACKAGE}.schemas.permission",
    f"{_PACKAGE}.services.icon_store",
    f"{_PACKAGE}.services.permission_meta",
)


class TestPermissionMetaPackageShape(PlatformUnitCase):
    """包与模块均可导入（包声明文件的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """七个包（域根与六个分层 / 子域包）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """十四个逻辑模块逐个可导入且模块名一致。"""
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

    async def test_public_declares_explicit_exports(self) -> None:
        """域出口显式声明 `__all__` 且不含私有名（唯一跨域引用面必须可审计）。"""
        module = importlib.import_module(f"{_PACKAGE}.public")
        symbols = list(module.__all__)

        assert symbols
        assert all(not symbol.startswith("_") for symbol in symbols)
        assert len(set(symbols)) == len(symbols)
