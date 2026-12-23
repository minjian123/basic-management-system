"""开放接口服务包形状（Kiwi 3612）：包可导入、域出口与空模型清单可解析。

纯声明模块（`public.py` / 各层 `__init__.py`、入口 `asgi` / `__main__`）不承载运行期逻辑，业务用例
天然不触达；本文件按《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from bms_open.domains import DOMAINS
from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3612)

_PACKAGE = "bms_open"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.models",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.open",
    f"{_PACKAGE}.domains.open.api",
    f"{_PACKAGE}.domains.open.models",
    f"{_PACKAGE}.domains.open.repositories",
    f"{_PACKAGE}.domains.open.schemas",
    f"{_PACKAGE}.domains.open.services",
)
_MODULES = (
    f"{_PACKAGE}.__main__",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.asgi",
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.domains.open.public",
)


class TestOpenPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十个包（服务根 / 顶层三层 / 域根与域内五层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、ASGI、域出口与主工厂入口五个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_asgi_entry_builds_application(self) -> None:
        """ASGI 入口在导入期即构造应用（`hypercorn bms_open.asgi:app` 的唯一依赖）。"""
        module = importlib.import_module(f"{_PACKAGE}.asgi")

        assert module.app.title

    async def test_main_guard_does_not_start_service(self) -> None:
        """`__main__` 模块导入不触发 `run_service`（守卫由 `if __name__` 承担）。"""
        module = importlib.import_module(f"{_PACKAGE}.__main__")

        assert module.__name__ == f"{_PACKAGE}.__main__"

    async def test_domain_exports_single_empty_placeholder(self) -> None:
        """只有一个域出口（open），且当前为显式空占位。"""
        exports = domain_exports(_PACKAGE)

        assert list(exports) == [f"{_PACKAGE}.domains.open.public"]
        assert list(next(iter(exports.values())).__all__) == []

    async def test_domains_declaration(self) -> None:
        """本服务承载的业务域为 `open`（与域布局反向一致）。"""
        assert list(DOMAINS) == ["open"]

    async def test_model_modules_registered(self) -> None:
        """模型清单指向 webhook 两表模型模块（`sys_open_log` 归平台审计域，不建实体模型）。"""
        assert list(model_modules("open")) == ["bms_open.domains.open.models.webhook"]
