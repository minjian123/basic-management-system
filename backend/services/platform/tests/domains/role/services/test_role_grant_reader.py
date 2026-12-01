"""角色授权读面（Kiwi 3156）：类型映射 / 授权条目 / 数据范围。

`services/role_grant_reader.py` 是 `RoleGrantPort` 的实现：权限解析所需的三类读，统一回 DTO。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.role import PERM_TYPE_MENU, POLICY_TYPE_SELECT, ROLE_TYPE_SYSTEM
from bms_platform.domains.role.dto import RoleDataScopeEntry, RolePermissionEntry
from bms_platform.domains.role.services.role_grant_reader import RoleGrantReader
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3156)


class TestRoleGrantReader(PlatformTenantDbCase):
    """三类批量读。"""

    async def test_list_role_types_only_hits(self) -> None:
        """主键映射只含命中的角色（未命中项跳过）。"""
        role = await self.create_role(suffix="gr1", role_type=ROLE_TYPE_SYSTEM)

        mapping = await RoleGrantReader(self.session).list_role_types(
            ConcurrentStableList((int(role.id), 9_000_000_000_000_000_001))
        )

        assert dict(mapping) == {int(role.id): ROLE_TYPE_SYSTEM}

    async def test_list_role_types_empty(self) -> None:
        """空集合回空映射（不查库）。"""
        assert not await RoleGrantReader(self.session).list_role_types(ConcurrentStableList())

    async def test_list_permission_grants(self) -> None:
        """按角色批量取授权条目（DTO 形态）。"""
        role = await self.create_role(suffix="gr2")
        await self.create_role_permission(role_id=int(role.id), target_id=101, perm_type=PERM_TYPE_MENU)

        entries = await RoleGrantReader(self.session).list_permission_grants(ConcurrentStableList((int(role.id),)))

        assert len(entries) == 1
        assert isinstance(entries[0], RolePermissionEntry)
        assert (entries[0].perm_type, entries[0].target_id) == (PERM_TYPE_MENU, 101)

    async def test_list_permission_grants_empty(self) -> None:
        """空集合回空（`list_by_roles` 的空集分支）。"""
        assert not await RoleGrantReader(self.session).list_permission_grants(ConcurrentStableList())

    async def test_list_data_scopes(self) -> None:
        """按角色批量取数据权限条目（配置拷贝为插入序集合）。"""
        role = await self.create_role(suffix="gr3")
        await self.create_data_scope(role_id=int(role.id), data_source_key="dept", policy_type=POLICY_TYPE_SELECT)

        entries = await RoleGrantReader(self.session).list_data_scopes(ConcurrentStableList((int(role.id),)))

        assert len(entries) == 1
        assert isinstance(entries[0], RoleDataScopeEntry)
        assert (entries[0].data_source_key, entries[0].policy_type) == ("dept", POLICY_TYPE_SELECT)

    async def test_list_data_scopes_empty(self) -> None:
        """空集合回空。"""
        assert not await RoleGrantReader(self.session).list_data_scopes(ConcurrentStableList())
