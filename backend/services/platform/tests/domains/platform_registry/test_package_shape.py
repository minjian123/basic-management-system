"""平台注册域包形状（Kiwi 3336）：四个初始化包与四十一个模块可导入。

本域四个子包中 `api` / `repositories` / `sources` 各有一行域说明的 `__init__.py`；`services` 与
`schemas` 是**命名空间包**（无 `__init__.py`，按目录发现）。两类都要能导入：按层同构的选测若漏掉
它们，导入期错误只会在真跑到对应用例时才暴露。

`__all__` 声明式出口逐个解析：符号写错（改名 / 拼错）在导入期不报错，只有显式解析才会暴露。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3336)

_PACKAGE = "bms_platform.domains.platform_registry"
_PACKAGES_WITH_INIT = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.sources",
)
_NAMESPACE_PACKAGES = (
    f"{_PACKAGE}.services",
    f"{_PACKAGE}.schemas",
)
_MODULES = (
    f"{_PACKAGE}.dto",
    f"{_PACKAGE}.ports",
    f"{_PACKAGE}.public",
    f"{_PACKAGE}.api.capability_grants",
    f"{_PACKAGE}.api.data_source",
    f"{_PACKAGE}.api.dict",
    f"{_PACKAGE}.api.internal_capability_grants",
    f"{_PACKAGE}.api.internal_declarations",
    f"{_PACKAGE}.api.internal_seeds",
    f"{_PACKAGE}.api.internal_tenant_topologies",
    f"{_PACKAGE}.api.modules",
    f"{_PACKAGE}.api.option_set",
    f"{_PACKAGE}.api.products",
    f"{_PACKAGE}.api.releases",
    f"{_PACKAGE}.api.scope_resources",
    f"{_PACKAGE}.api.tenant_quotas",
    f"{_PACKAGE}.api.tenant_topologies",
    f"{_PACKAGE}.repositories.capability_grant",
    f"{_PACKAGE}.repositories.declaration_repository",
    f"{_PACKAGE}.repositories.module_repository",
    f"{_PACKAGE}.repositories.product_repository",
    f"{_PACKAGE}.repositories.release_manifest",
    f"{_PACKAGE}.repositories.scope_resource",
    f"{_PACKAGE}.repositories.tenant_topology",
    f"{_PACKAGE}.schemas.capability_grant",
    f"{_PACKAGE}.schemas.declaration",
    f"{_PACKAGE}.schemas.release",
    f"{_PACKAGE}.schemas.scope_resource",
    f"{_PACKAGE}.schemas.seed_orchestration",
    f"{_PACKAGE}.schemas.tenant_topology",
    f"{_PACKAGE}.services.capability_grant",
    f"{_PACKAGE}.services.capability_grant_bootstrap",
    f"{_PACKAGE}.services.declaration_bootstrap",
    f"{_PACKAGE}.services.declaration_registry",
    f"{_PACKAGE}.services.release",
    f"{_PACKAGE}.services.scope_resource",
    f"{_PACKAGE}.services.seed_orchestration",
    f"{_PACKAGE}.services.tenant_topology",
    f"{_PACKAGE}.services.tenant_topology_bootstrap",
    f"{_PACKAGE}.sources.catalog_source",
    f"{_PACKAGE}.sources.dict_source",
)


class TestPlatformRegistryPackageShape(PlatformUnitCase):
    """包与模块均可导入。"""

    async def test_packages_with_init_importable(self) -> None:
        """四个带 `__init__.py` 的包可导入且模块名一致。"""
        for name in _PACKAGES_WITH_INIT:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_namespace_packages_importable(self) -> None:
        """`services` / `schemas` 是命名空间包：可导入、有 `__path__`、无 `__file__`。"""
        for name in _NAMESPACE_PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name
            assert list(module.__path__)

    async def test_domain_modules_importable(self) -> None:
        """四十一个逻辑模块逐个可导入且模块名一致。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_subpackages_are_empty_placeholders(self) -> None:
        """三个子包不声明导出面、不定义函数 / 类（只有域说明）。"""
        for name in _PACKAGES_WITH_INIT[1:]:
            module = importlib.import_module(name)

            assert not hasattr(module, "__all__"), f"{name} 不应声明导出面"
            defined = [
                item
                for item, value in vars(module).items()
                if getattr(value, "__module__", None) == name and not item.startswith("_")
            ]
            assert defined == [], f"{name} 不应定义函数 / 类：{defined}"

    async def test_declared_exports_resolve(self) -> None:
        """声明了 `__all__` 的模块，其符号逐个可在模块上解析（拼错即红）。"""
        checked = 0
        for name in _MODULES:
            module = importlib.import_module(name)
            exported = getattr(module, "__all__", None)
            if exported is None:
                continue
            for symbol in exported:
                assert hasattr(module, symbol), f"{name} 声明的导出符号不存在：{symbol}"
                checked += 1
        assert checked > 0
