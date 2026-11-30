"""平台导出定义装配（Kiwi 3066）：用户 / 角色两个导出定义登记与取数。

导出定义本身在各自域内，服务根只做**统一登记**（API 与作业 worker 共用同一装配函数）。
"""

from __future__ import annotations

import pytest

from bms_core.transfer.export_definition import ExportDefinitionRegistry
from bms_platform.exports import build_export_definitions
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3066)


class TestExportDefinitions(PlatformUnitCase):
    """导出定义注册表。"""

    def test_registers_users_and_roles(self) -> None:
        """注册表含用户与角色两个定义，业务键与标题固定。"""
        registry = build_export_definitions()

        assert isinstance(registry, ExportDefinitionRegistry)
        assert set(registry.all()) == {"users", "roles"}

        users = registry.get("users")
        assert users is not None
        assert users.title == "用户"
        assert [column.key for column in users.columns] == [
            "username",
            "name",
            "phone",
            "email",
            "status",
            "last_login_at",
        ]

        roles = registry.get("roles")
        assert roles is not None
        assert roles.title == "角色"
        assert [column.key for column in roles.columns] == ["code", "name", "role_type", "status", "created_at"]

    def test_unknown_biz_returns_none(self) -> None:
        """未登记的业务键返回 None（不抛错，由调用方转 404）。"""
        assert build_export_definitions().get("no-such-biz") is None

    def test_each_call_builds_independent_registry(self) -> None:
        """每次装配都是新注册表（同进程内多次装配互不污染）。"""
        first = build_export_definitions()
        second = build_export_definitions()

        assert first is not second
        assert set(first.all()) == set(second.all())
