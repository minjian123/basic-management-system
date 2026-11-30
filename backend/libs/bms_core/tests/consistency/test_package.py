"""一致性域包出口（Kiwi 2994）。

为什么钉住：一致性屏障是「写方提交后、执行方执行前等待收敛」的唯一入口，包出口漏导出会让
装配期按配置解析不到实现，错误只在启动时才暴露。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2994)


class TestConsistencyPackage(UnitCase):
    """包级出口：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.consistency")

        assert module.__doc__ is not None
        assert "一致性屏障" in module.__doc__

    def test_submodules_are_importable(self) -> None:
        """三个子模块按包路径可导入（契约 / 占位 / 真实实现）。"""
        for name in ("base", "null", "redis"):
            module = importlib.import_module(f"bms_core.consistency.{name}")

            assert module.__name__ == f"bms_core.consistency.{name}"
