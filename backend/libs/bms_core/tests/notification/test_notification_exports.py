"""通知能力域包出口（Kiwi 2929）。

为什么钉住：包根只写域说明、不另起导出面（契约一律从子模块取，避免循环导入与两份导出清单）。
但子模块必须都能导入——`notification.request` 会把「业务请求 → 发件箱」这条链带进来，
导入失败等于业务方无法发通知请求。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import notification
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2929)

_SUBMODULES = (
    "base",
    "null",
    "preference",
    "preference_http",
    "preference_null",
    "request",
    "types",
)


class TestNotificationPackageExports(UnitCase):
    """包出口：只留域说明，子模块可逐一导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`（导出面归子模块）。"""
        assert notification.__doc__ is not None
        assert "notification" in notification.__doc__
        assert not getattr(notification, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """七个子模块全部可导入（含请求事件与跨服务偏好读取）。"""
        for name in _SUBMODULES:
            module = importlib.import_module(f"bms_core.notification.{name}")

            assert module.__name__ == f"bms_core.notification.{name}"
