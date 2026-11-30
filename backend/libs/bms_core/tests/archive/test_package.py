"""归档能力域包出口（Kiwi 3058）。

为什么钉住：域包目前只承载说明（契约在 `base` 子模块）——包本身可导入是装配期识别域身份的前提。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3058)


class TestArchivePackage(UnitCase):
    """包级：域说明与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明。"""
        package = importlib.import_module("bms_core.archive")

        assert package.__doc__ is not None
        assert "归档能力域" in package.__doc__

    def test_submodules_are_importable(self) -> None:
        """两个子模块按包路径可导入（契约 / 占位）。"""
        for name in ("base", "null"):
            module = importlib.import_module(f"bms_core.archive.{name}")

            assert module.__name__ == f"bms_core.archive.{name}"
