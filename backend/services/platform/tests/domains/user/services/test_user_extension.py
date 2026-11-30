"""用户扩展服务（Kiwi 3113）：列示 / 新增冲突 / 更新冲突与缺失。"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConflictError, NotFoundError
from bms_platform.domains.user.repositories.user_extension import UserExtensionRepository
from bms_platform.domains.user.services.user_extension import UserExtensionService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3113)


class TestUserExtensionService(PlatformTenantDbCase):
    """扩展信息的读写事务边界。"""

    def _service(self) -> UserExtensionService:
        """构造扩展信息服务（请求级会话与工作单元）。

        Returns:
            UserExtensionService: 服务实例。
        """
        return UserExtensionService(UserExtensionRepository(self.session), self.uow)

    async def test_list_returns_empty_for_new_user(self) -> None:
        """新用户没有扩展信息（空清单）。"""
        user = await self.create_user(suffix="ext-svc-empty")

        assert not await self._service().list_by_user(int(user.id))

    async def test_create_then_list(self) -> None:
        """新增后按用户列示可见，备注可为空。"""
        user = await self.create_user(suffix="ext-svc-create")
        service = self._service()

        created = await service.create_extension(user_id=int(user.id), label="vip", remark=None)
        rows = await service.list_by_user(int(user.id))

        assert [row.id for row in rows] == [created.id]
        assert created.mid == user.id
        assert created.remark is None

    async def test_create_rejects_duplicate_label(self) -> None:
        """同用户同标签冲突（10003）。"""
        user = await self.create_user(suffix="ext-svc-dup")
        service = self._service()
        await service.create_extension(user_id=int(user.id), label="vip", remark=None)

        with pytest.raises(ConflictError):
            await service.create_extension(user_id=int(user.id), label="vip", remark="重复")

    async def test_update_replaces_label_and_clears_remark(self) -> None:
        """更新整体替换：标签改名、备注传 None 即清空。"""
        user = await self.create_user(suffix="ext-svc-update")
        service = self._service()
        created = await service.create_extension(user_id=int(user.id), label="old", remark="备注")

        updated = await service.update_extension(int(created.id), label="new", remark=None)

        assert updated.label == "new"
        assert updated.remark is None

    async def test_update_rejects_label_taken_by_sibling(self) -> None:
        """改后与同用户其它行同标签即拒（10003）。"""
        user = await self.create_user(suffix="ext-svc-conflict")
        service = self._service()
        first = await service.create_extension(user_id=int(user.id), label="a", remark=None)
        await service.create_extension(user_id=int(user.id), label="b", remark=None)

        with pytest.raises(ConflictError):
            await service.update_extension(int(first.id), label="b", remark=None)

    async def test_update_absent_record_raises_not_found(self) -> None:
        """记录不存在（10002）。"""
        service = self._service()

        with pytest.raises(NotFoundError):
            await service.update_extension(9_000_000_000_000_000_001, label="x", remark=None)
