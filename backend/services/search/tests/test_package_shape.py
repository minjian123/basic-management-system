"""检索服务包形状（Kiwi 3358）：包可导入、域出口与模型清单可解析。

纯声明模块（`public.py` / `models/__init__.py`）不承载运行期逻辑，业务用例天然不触达；
本文件按《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3358)

_PACKAGE = "bms_search"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.search",
    f"{_PACKAGE}.domains.search.api",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.domains.search.api.search",
    f"{_PACKAGE}.domains.search.public",
)


class TestSearchPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """五个包（服务根、api、domains、域根、域 api）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、域路由与域出口四个顶层模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_cover_all_domains(self) -> None:
        """每个域都给出 `public.py` 出口，且当前为显式空占位（不臆造导出）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.search.public"]
        assert next(iter(exports.values())).__all__ == []

    async def test_model_modules_empty(self) -> None:
        """检索服务无私有模型：`models` 子包声明空清单，导入链不因缺模块失败。"""
        assert list(model_modules("search")) == []
