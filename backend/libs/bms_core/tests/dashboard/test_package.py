"""首页工作台卡片域包出口（Kiwi 3054）。

为什么钉住：域包目前只承载说明（卡片契约在 `base` 子模块）——包本身可导入是装配期识别域身份的
前提，漏了会让「按域取能力」的清单扫描直接少一个域。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3054)


class TestDashboardPackage(UnitCase):
    """包级：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        package = importlib.import_module("bms_core.dashboard")

        assert package.__doc__ is not None
        assert "首页工作台" in package.__doc__

    def test_submodules_are_importable(self) -> None:
        """三个子模块按包路径可导入（契约 / 布局纯函数 / 占位）。"""
        for name in ("base", "layout", "null"):
            module = importlib.import_module(f"bms_core.dashboard.{name}")

            assert module.__name__ == f"bms_core.dashboard.{name}"
