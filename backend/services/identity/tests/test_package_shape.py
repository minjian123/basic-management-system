"""认证与身份服务包形状：包可导入、域出口与模型清单可解析。

纯声明模块（两个 `public.py` 与各层 `__init__.py`）不承载运行期逻辑，业务用例天然不触达；本文件
按《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。identity 的 ORM 模型
已整包下沉 `bms_core.models.identity`（14_01），故本服务**没有**私有模型模块清单。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3441)

_PACKAGE = "bms_identity"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.auth",
    f"{_PACKAGE}.domains.auth.api",
    f"{_PACKAGE}.domains.auth.repositories",
    f"{_PACKAGE}.domains.auth.schemas",
    f"{_PACKAGE}.domains.auth.services",
    f"{_PACKAGE}.domains.identity_federation",
    f"{_PACKAGE}.domains.identity_federation.api",
    f"{_PACKAGE}.domains.identity_federation.repositories",
    f"{_PACKAGE}.domains.identity_federation.schemas",
    f"{_PACKAGE}.domains.identity_federation.services",
    f"{_PACKAGE}.permission",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.__main__",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.api.tenancy",
    f"{_PACKAGE}.domains.auth.public",
    f"{_PACKAGE}.domains.identity_federation.public",
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.permission",
    f"{_PACKAGE}.permission.source",
    f"{_PACKAGE}.schemas.permission",
    f"{_PACKAGE}.services.platform_client",
    f"{_PACKAGE}.wiring",
)


class TestIdentityPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十七个包（服务根 / 顶层四层 / 两域与域内四层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、租户解析、域出口与权限接入等十一个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_asgi_entry_builds_application(self) -> None:
        """ASGI 入口在导入期即构造应用（`hypercorn bms_identity.asgi:app` 的唯一依赖）。"""
        module = importlib.import_module(f"{_PACKAGE}.asgi")

        assert module.app.title

    async def test_domain_exports_cover_both_domains(self) -> None:
        """两个域各一个出口：auth 交三符号、federation 保持空占位。"""
        exports = domain_exports(_PACKAGE)

        assert list(exports) == [
            f"{_PACKAGE}.domains.auth.public",
            f"{_PACKAGE}.domains.identity_federation.public",
        ]
        assert list(exports[f"{_PACKAGE}.domains.auth.public"].__all__) == [
            "IssuedSession",
            "SessionCookiePolicy",
            "SessionIssuerPort",
        ]
        assert list(exports[f"{_PACKAGE}.domains.identity_federation.public"].__all__) == []

    async def test_no_private_model_modules(self) -> None:
        """模型整包下沉基座后本服务没有私有模型清单（迁移链不会漏建表）。"""
        assert list(model_modules("identity")) == []
