"""通知服务包形状：包可导入、域出口与模型清单可解析。

纯声明模块（`public.py` / 各层 `__init__.py`）不承载运行期逻辑，业务用例天然不触达；本文件按
《AI开发规范》「纯声明模块用可导入 / 可解析护栏用例覆盖」口径补齐覆盖。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3404)

_PACKAGE = "bms_notification"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.notification",
    f"{_PACKAGE}.domains.notification.api",
    f"{_PACKAGE}.domains.notification.channels",
    f"{_PACKAGE}.domains.notification.models",
    f"{_PACKAGE}.models",
    f"{_PACKAGE}.repositories",
    f"{_PACKAGE}.schemas",
    f"{_PACKAGE}.services",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.__main__",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.asgi",
    f"{_PACKAGE}.jobs",
    f"{_PACKAGE}.domains.notification.public",
)


class TestNotificationPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """十一个包（服务根 / 四层 / 域根与域内三层）逐个可导入且模块名一致。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、ASGI 入口、worker 入口与域出口六个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_cover_all_domains(self) -> None:
        """域出口只有一个（通知域），且导出面非空（跨域引用经此唯一入口）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.notification.public"]
        assert len(next(iter(exports.values())).__all__) == 14

    async def test_model_modules_declared(self) -> None:
        """本服务四个私有模型模块（站内信 / 公告 / 邮件 / 短信）可导入且顺序固定。"""
        assert list(model_modules("notification")) == [
            "bms_notification.domains.notification.models.notification",
            "bms_notification.domains.notification.models.notice",
            "bms_notification.domains.notification.models.mail",
            "bms_notification.domains.notification.models.sms",
        ]
