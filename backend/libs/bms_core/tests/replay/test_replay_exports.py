"""防重放包出口（Kiwi 2946）。

为什么钉住：包根只写域说明、不另起导出面；契约与占位实现两个子模块必须都能导入——
开放接口装配在启动期按 `provider` 解析守卫，导入失败只能等到服务拒启才发现。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core import replay
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2946)


class TestReplayPackageExports(UnitCase):
    """包出口：只留域说明，两个子模块可导入。"""

    def test_package_root_has_docstring_but_no_export_surface(self) -> None:
        """包根不声明 `__all__`。"""
        assert replay.__doc__ is not None
        assert "防重放" in replay.__doc__
        assert not getattr(replay, "__all__", None)

    def test_every_submodule_imports(self) -> None:
        """契约与占位实现都可导入。"""
        for name in ("base", "null"):
            module = importlib.import_module(f"bms_core.replay.{name}")

            assert module.__name__ == f"bms_core.replay.{name}"
