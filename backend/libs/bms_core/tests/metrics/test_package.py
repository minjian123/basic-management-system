"""指标域包出口（Kiwi 2980）。

为什么钉住：包出口是能力域唯一门面，子模块改名 / 漏导出会让装配期按配置解析实现时找不到入口，
而这类错误只在启动装配时才暴露。这里以「域说明 + 子模块可导入」把出口钉住。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2980)


class TestMetricsPackage(UnitCase):
    """包级出口：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.metrics")

        assert module.__doc__ is not None
        assert "指标能力域" in module.__doc__

    def test_submodules_are_importable(self) -> None:
        """三个子模块按包路径可导入（契约 / 占位 / 真实实现）。"""
        for name in ("base", "null", "prometheus"):
            module = importlib.import_module(f"bms_core.metrics.{name}")

            assert module.__name__ == f"bms_core.metrics.{name}"
