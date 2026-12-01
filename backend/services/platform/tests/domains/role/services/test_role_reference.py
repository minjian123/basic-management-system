"""角色引用面（Kiwi 3155）：字典数据源用的启用角色清单。

`services/role_reference.py` 是 `RoleReferencePort` 的实现，只读、只回摘要。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.role.dto import RoleSummary
from bms_platform.domains.role.services.role_reference import RoleReferenceService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3155)


class TestRoleReferenceService(PlatformTenantDbCase):
    """启用角色清单。"""

    async def test_list_options_only_enabled(self) -> None:
        """只回启用角色，停用角色不出现。"""
        enabled = await self.create_role(suffix="r1")
        disabled = await self.create_role(suffix="r2", status="disabled")

        rows = await RoleReferenceService(self.session).list_options()
        ids = {row.id for row in rows}

        assert int(enabled.id) in ids
        assert int(disabled.id) not in ids
        assert all(isinstance(row, RoleSummary) for row in rows)
        assert all(row.status == "enabled" for row in rows)

    async def test_list_options_ordered_by_id(self) -> None:
        """清单按角色主键升序（全局有序，便于前端稳定渲染）。"""
        await self.create_role(suffix="r3")
        await self.create_role(suffix="r4")

        rows = await RoleReferenceService(self.session).list_options()

        ids = [row.id for row in rows]
        assert ids == sorted(ids)
