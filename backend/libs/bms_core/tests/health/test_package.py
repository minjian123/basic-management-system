"""健康域包出口（Kiwi 2989）。

为什么钉住：`/readyz` 的就绪判定链全部经本域包取用，包出口漏导出会让装配期解析不到注册表实现，
表现为启动失败而不是探针降级。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2989)


class TestHealthPackage(UnitCase):
    """包级出口：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.health")

        assert module.__doc__ is not None
        assert "健康检查能力域" in module.__doc__

    def test_submodules_are_importable(self) -> None:
        """四个子模块按包路径可导入（契约 / 真实探针 / 占位 / 真实注册表）。"""
        for name in ("base", "checks", "null", "registry"):
            module = importlib.import_module(f"bms_core.health.{name}")

            assert module.__name__ == f"bms_core.health.{name}"
