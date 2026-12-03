"""租户服务包形状（Kiwi 3381）：包可导入、域出口与模型清单可解析。

纯声明模块（`public.py` / 各层 `__init__.py`）不承载运行期逻辑，业务用例天然不触达；本文件按
《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3381)

_PACKAGE = "bms_tenant"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.tenant",
    f"{_PACKAGE}.domains.tenant.api",
    f"{_PACKAGE}.domains.tenant.repositories",
    f"{_PACKAGE}.domains.tenant.schemas",
    f"{_PACKAGE}.domains.tenant.services",
    f"{_PACKAGE}.domains.tenant.sources",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
    f"{_PACKAGE}.sources",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.__main__",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.asgi",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.domains.tenant.public",
)


class TestTenantPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十三个包（服务根 / 五层 / 域根与域内五层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、ASGI 入口、worker 入口与域出口五个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_cover_all_domains(self) -> None:
        """每个域都给出 `public.py` 出口，且当前为显式空占位（不臆造导出）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.tenant.public"]
        assert next(iter(exports.values())).__all__ == []

    async def test_model_modules_empty(self) -> None:
        """租户服务无私有模型：`models` 子包缺省为空清单，导入链不因缺模块失败。"""
        assert list(model_modules("tenant")) == []
