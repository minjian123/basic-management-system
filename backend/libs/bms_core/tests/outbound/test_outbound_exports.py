"""出站集成包出口（Kiwi 2937）。

为什么钉住：包根只写域说明、不另起导出面；两个契约子模块必须都能导入——
`provider = "http"` 的装配依赖它们，导入失败只能在服务启动期暴露。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import outbound
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2937)


class TestOutboundPackageExports(UnitCase):
    """包出口：只留域说明，契约子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`。"""
        assert outbound.__doc__ is not None
        assert "出站" in outbound.__doc__
        assert not getattr(outbound, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """HTTP / Webhook / 占位实现三个子模块都可导入。"""
        for name in ("http", "null", "webhook"):
            module = importlib.import_module(f"bms_core.outbound.{name}")

            assert module.__name__ == f"bms_core.outbound.{name}"
