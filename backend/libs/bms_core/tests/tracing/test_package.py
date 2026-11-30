"""链路域包出口（Kiwi 2984）。

为什么钉住：链路 id 是日志 / 审计 / 跨服务贯通的统一关联键，包出口漏导出会让装配期按配置解析不到
链路实现，表现为启动失败或日志里 trace_id 静默为空。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2984)


class TestTracingPackage(UnitCase):
    """包级出口：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.tracing")

        assert module.__doc__ is not None
        assert "链路" in module.__doc__

    def test_submodules_are_importable(self) -> None:
        """四个子模块按包路径可导入（契约 / 占位 / 真实实现 / 全局装配）。"""
        for name in ("base", "null", "otel", "setup"):
            module = importlib.import_module(f"bms_core.tracing.{name}")

            assert module.__name__ == f"bms_core.tracing.{name}"
