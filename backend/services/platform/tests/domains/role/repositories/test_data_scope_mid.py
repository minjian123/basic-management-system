"""角色数据范围仓储按 `mid` 归属（02_15 明细归属列收口，Kiwi 3088）。

守 `DataScopeRepository` 的三处：按角色列示、按角色集合列示、按角色批量软删。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.platform.role import SysRole
from bms_platform.domains.role.repositories.role import DataScopeRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3088)


class TestDataScopeRepository(PlatformTenantDbCase):
    """`sys_data_scope.mid` 的读写路径。"""

    async def test_list_and_delete_by_mid(self) -> None:
        """按 `mid` 列示（单 / 集合）与批量软删。"""
        role = SysRole(code=self.ns.code("scope-role"), name="范围角色")
        self.db.add(role)
        await self.db.flush()

        repository = DataScopeRepository(self.db)
        created = await repository.create(
            mid=int(role.id),
            data_source_key="dept",
            policy_type="select",
            config=ConcurrentStableList(),
        )

        assert [row.id for row in await repository.list_by_role(int(role.id))] == [created.id]
        listed = await repository.list_by_roles(ConcurrentStableSet({int(role.id)}))
        assert [row.id for row in listed] == [created.id]

        await repository.delete_by_role(int(role.id))

        assert await repository.list_by_role(int(role.id)) == []
