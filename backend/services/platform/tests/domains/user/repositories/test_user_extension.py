"""用户扩展仓储（Kiwi 3099）：按用户列示保序 / 同标签探测 / 软删后不再出现。"""

from __future__ import annotations

import pytest

from bms_platform.domains.user.repositories.user_extension import UserExtensionRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3099)


class TestUserExtensionRepository(PlatformTenantDbCase):
    """扩展信息按归属用户读写。"""

    async def test_list_by_user_keeps_insert_order(self) -> None:
        """按用户列示（主键升序＝插入序），他人行不出现。"""
        owner = await self.create_user(suffix="ext-owner")
        other = await self.create_user(suffix="ext-other")
        repository = UserExtensionRepository(self.session)
        first = await repository.create(mid=int(owner.id), label="a", remark="一")
        second = await repository.create(mid=int(owner.id), label="b", remark=None)
        await repository.create(mid=int(other.id), label="a", remark="他人")

        rows = await repository.list_by_user(int(owner.id))

        assert [row.id for row in rows] == [first.id, second.id]
        assert rows[1].remark is None

    async def test_get_by_label_hits_same_user_only(self) -> None:
        """同标签跨用户互不干扰；不存在返回 None。"""
        owner = await self.create_user(suffix="ext-label")
        other = await self.create_user(suffix="ext-label-other")
        repository = UserExtensionRepository(self.session)
        created = await repository.create(mid=int(owner.id), label="vip", remark="r")
        await repository.create(mid=int(other.id), label="vip", remark="他人")

        found = await repository.get_by_label(int(owner.id), "vip")
        absent = await repository.get_by_label(int(owner.id), "absent")

        assert found is not None
        assert found.id == created.id
        assert absent is None

    async def test_soft_deleted_row_disappears(self) -> None:
        """软删后列示与探测都不再返回该行。"""
        owner = await self.create_user(suffix="ext-soft")
        repository = UserExtensionRepository(self.session)
        created = await repository.create(mid=int(owner.id), label="gone", remark=None)

        await repository.soft_delete(int(created.id))

        assert not await repository.list_by_user(int(owner.id))
        assert await repository.get_by_label(int(owner.id), "gone") is None
