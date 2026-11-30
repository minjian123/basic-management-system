"""审计域包出口（Kiwi 2998）。

为什么钉住：审计域是「写库即留痕」的落点，包出口漏导出会让装配期解析不到捕获 / 链实现，
而审计缺位属合规问题，不能只在启动后才发现。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2998)

_SUBMODULES = (
    "base",
    "classes",
    "db_capturer",
    "emit",
    "events",
    "field_capture",
    "hashchain",
    "null",
    "observability",
    "query_range",
    "sha256",
    "shard_repository",
    "shards",
    "staging",
    "tables",
    "verifier",
)


class TestAuditPackage(UnitCase):
    """包级出口：域说明与全部子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.audit")

        assert module.__doc__ is not None
        assert "审计" in module.__doc__

    def test_all_submodules_are_importable(self) -> None:
        """全部子模块按包路径可导入（捕获 / 事件 / 链 / 分片 / 校验）。"""
        for name in _SUBMODULES:
            module = importlib.import_module(f"bms_core.audit.{name}")

            assert module.__name__ == f"bms_core.audit.{name}"
