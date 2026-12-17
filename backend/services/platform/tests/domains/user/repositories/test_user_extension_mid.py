"""用户扩展仓储按 `mid` 归属（02_15 明细归属列收口，Kiwi 3088）。

守两处改动：`list_by_user` 与 `get_by_label` 的归属条件从具名列改为固定 `mid`。
"""

from __future__ import annotations

import pytest

from bms_core.models.platform.user import SysUser
from bms_platform.domains.user.repositories.user_extension import UserExtensionRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3088)


class TestUserExtensionRepository(PlatformTenantDbCase):
    """`sys_user_extension.mid` 的读写路径。"""

    async def test_list_and_lookup_by_mid(self) -> None:
        """按 `mid` 列示与按标签查：行的归属由 `mid` 表达。"""
        user = SysUser(username=self.ns.code("ext-user"), password_hash="x", name="扩展用户")
        self.db.add(user)
        await self.db.flush()

        repository = UserExtensionRepository(self.db)
        created = await repository.create(mid=int(user.id), label="备注", remark="r")

        rows = await repository.list_by_user(int(user.id))
        assert [row.id for row in rows] == [created.id]
        found = await repository.get_by_label(int(user.id), "备注")
        assert found is not None
        assert found.id == created.id
