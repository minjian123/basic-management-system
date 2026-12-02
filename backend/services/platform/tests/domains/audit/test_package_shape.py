"""审计域包形状（Kiwi 3310）：四个包与五个逻辑模块可导入。

本域**没有** `repositories` 包：分片仓储与链校验器都取自基座（`bms_core.audit`），域内只留
「查询编排 + 链校验委托」两件事——包结构跟着依赖方向走，不为了对称硬造一层。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3310)

_PACKAGE = "bms_platform.domains.audit"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.api.chain",
    f"{_PACKAGE}.api.data_changes",
    f"{_PACKAGE}.schemas.data_change",
    f"{_PACKAGE}.services.data_change",
)


class TestAuditPackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_importable(self) -> None:
        """四个包可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_modules_importable(self) -> None:
        """五个逻辑模块逐个可导入且模块名一致。"""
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

    async def test_subpackages_are_placeholders(self) -> None:
        """子包只放一行占位 docstring：不声明导出面、不定义函数 / 类。"""
        for name in _PACKAGES[1:]:
            module = importlib.import_module(name)

            assert not hasattr(module, "__all__"), f"{name} 不应声明导出面"
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]
            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"

    async def test_no_repositories_package(self) -> None:
        """本域不设 `repositories` 层（仓储取自基座）。"""
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(f"{_PACKAGE}.repositories")
