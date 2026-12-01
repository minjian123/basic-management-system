"""角色读面（Kiwi 3154）：单条 / 批量 / 按用户与按码取 DTO。

`services/role_query.py` 是 `RoleQueryPort` 的实现：出口只回不可变 DTO，不回 ORM 模型。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.role.dto import RoleDetailSnapshot, RoleSummary
from bms_platform.domains.role.services.role_query import RoleQueryService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3154)


class TestRoleQueryService(PlatformTenantDbCase):
    """单条 / 批量 / 按用户 / 按码。"""

    async def test_get_hit_and_miss(self) -> None:
        """命中回详情快照（含版本），未命中回 None。"""
        role = await self.create_role(suffix="q1")
        service = RoleQueryService(self.session)

        found = await service.get(int(role.id))
        absent = await service.get(9_000_000_000_000_000_001)

        assert isinstance(found, RoleDetailSnapshot)
        assert found.code == self.ns.code("q1")
        assert found.version >= 1
        assert absent is None

    async def test_list_by_ids_skips_absent_and_orders(self) -> None:
        """批量取按要求返回、未命中项跳过，顺序按主键升序。"""
        first = await self.create_role(suffix="q2a")
        second = await self.create_role(suffix="q2b")
        service = RoleQueryService(self.session)

        rows = await service.list_by_ids(
            ConcurrentStableList((int(second.id), int(first.id), 9_000_000_000_000_000_001))
        )

        assert [row.id for row in rows] == [int(first.id), int(second.id)]
        assert all(isinstance(row, RoleSummary) for row in rows)

    async def test_list_by_ids_empty(self) -> None:
        """空集合直接回空。"""
        assert not await RoleQueryService(self.session).list_by_ids(ConcurrentStableList())

    async def test_list_by_user_without_assignment(self) -> None:
        """用户无直接角色时回空（不查角色表）。"""
        user = await self.create_user(suffix="q3")

        assert not await RoleQueryService(self.session).list_by_user(int(user.id))

    async def test_list_by_user_with_assignments(self) -> None:
        """用户有直接角色时按角色主键升序回摘要。"""
        user = await self.create_user(suffix="q4")
        first = await self.create_role(suffix="q4a")
        second = await self.create_role(suffix="q4b")
        await self.create_user_role(role_id=int(second.id), user_id=int(user.id))
        await self.create_user_role(role_id=int(first.id), user_id=int(user.id))

        rows = await RoleQueryService(self.session).list_by_user(int(user.id))

        assert [row.id for row in rows] == [int(first.id), int(second.id)]

    async def test_list_by_code(self) -> None:
        """按码命中回摘要、未命中回 None。"""
        await self.create_role(suffix="q5")
        service = RoleQueryService(self.session)

        found = await service.list_by_code(self.ns.code("q5"))

        assert found is not None
        assert found.code == self.ns.code("q5")
        assert await service.list_by_code(self.ns.code("q5-absent")) is None
