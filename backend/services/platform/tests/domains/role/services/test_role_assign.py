"""角色分配服务（Kiwi 3158）：已分配列表、幂等分配、解绑与版本递增。

`services/role_assign.py` 的分配表与用户表同库（租户库）：用户有效性校验与已分配列表都用同库
子查询；批量分配是幂等 upsert（已生效跳过、历史软删行恢复、其余新建）。
"""

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import RoleNotFoundError, RoleSubjectInvalidError
from bms_core.models.platform.role import SysUserRole
from bms_core.permission.version import permission_version_key
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.role_assign import RoleAssignService
from bms_platform.domains.user.public import UserRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3158)

_ABSENT_ID = 9_000_000_000_000_000_001


def _int_of(value: object) -> int:
    """把缓存取值收窄为整数（缺省按 0 计）。

    Args:
        value: 缓存返回值。

    Returns:
        int: 整数值；非整数按 0。
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class TestRoleAssignService(PlatformTenantDbCase):
    """分配 / 解绑 / 列表三类动作。"""

    def _service(self, cache: MemoryCacheRegion | None = None) -> RoleAssignService:
        """构造分配服务。

        Args:
            cache: 缓存域（None 取新建内存域）。

        Returns:
            RoleAssignService: 服务实例。
        """
        return RoleAssignService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            UserRepository(self.session),
            self.uow,
            cache if cache is not None else MemoryCacheRegion(),
        )

    async def test_list_assigned_requires_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().list_assigned(_ABSENT_ID, BasePageQuery(page=1, size=10))

    async def test_list_assigned_returns_users(self) -> None:
        """已分配列表回用户行与总数，关键字 / 状态过滤生效。"""
        role = await self.create_role(suffix="a1")
        user = await self.create_user(suffix="a1")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        service = self._service()

        rows, total = await service.list_assigned(int(role.id), BasePageQuery(page=1, size=10))
        filtered, filtered_total = await service.list_assigned(
            int(role.id), BasePageQuery(page=1, size=10), keyword=user.username
        )

        assert [row.id for row in rows] == [user.id]
        assert total == 1
        assert [row.id for row in filtered] == [user.id]
        assert filtered_total == 1

    async def test_assign_empty_list_is_noop(self) -> None:
        """空清单直接回空（不启事务、不动版本）。"""
        role = await self.create_role(suffix="a2")

        assert not await self._service().assign_users(int(role.id), ConcurrentStableList(), tenant_id=None)

    async def test_assign_requires_role(self) -> None:
        """角色不存在（30041）。"""
        user = await self.create_user(suffix="a3")

        with pytest.raises(RoleNotFoundError):
            await self._service().assign_users(_ABSENT_ID, ConcurrentStableList((int(user.id),)), tenant_id=None)

    async def test_assign_rejects_disabled_user(self) -> None:
        """停用用户不可分配（30045）。"""
        role = await self.create_role(suffix="a4")
        disabled = await self.create_user(suffix="a4", status="disabled")

        with pytest.raises(RoleSubjectInvalidError):
            await self._service().assign_users(int(role.id), ConcurrentStableList((int(disabled.id),)), tenant_id=None)

    async def test_assign_rejects_absent_user(self) -> None:
        """不存在的用户不可分配（30045）。"""
        role = await self.create_role(suffix="a4b")

        with pytest.raises(RoleSubjectInvalidError):
            await self._service().assign_users(int(role.id), ConcurrentStableList((_ABSENT_ID,)), tenant_id=None)

    async def test_assign_creates_and_dedupes(self) -> None:
        """重复主键去重后只建一行，回带去重同序清单。"""
        role = await self.create_role(suffix="a5")
        first = await self.create_user(suffix="a5a")
        second = await self.create_user(suffix="a5b")

        users = await self._service().assign_users(
            int(role.id),
            ConcurrentStableList((int(second.id), int(first.id), int(second.id))),
            tenant_id=None,
        )

        assert [user.id for user in users] == [second.id, first.id]
        assert await UserRoleRepository(self.session).count_by_role(int(role.id)) == 2

    async def test_assign_is_idempotent_and_restores_deleted(self) -> None:
        """已生效行跳过；历史软删行恢复同一行（不新增）。

        主键先取到局部变量：服务内部提交会让 ORM 实例过期，commit 之后再读 `role.id` 会触发
        非 greenlet 上下文的 IO（共享库并行档下暴露）。
        """
        role = await self.create_role(suffix="a6")
        user = await self.create_user(suffix="a6")
        role_id = int(role.id)
        user_id = int(user.id)
        repository = UserRoleRepository(self.session)
        original = await self.create_user_role(role_id=role_id, user_id=user_id)
        original_id = int(original.id)
        service = self._service()

        await service.assign_users(role_id, ConcurrentStableList((user_id,)), tenant_id=None)
        assert await repository.count_by_role(role_id) == 1

        await repository.soft_delete_by_role_user(role_id, user_id)
        await self.session.commit()
        assert await repository.count_by_role(role_id) == 0
        await self.session.rollback()

        await service.assign_users(role_id, ConcurrentStableList((user_id,)), tenant_id=None)
        restored = await self.session.get(SysUserRole, original_id, populate_existing=True)

        assert await repository.count_by_role(role_id) == 1
        assert restored is not None and restored.deleted_at is None

    async def test_assign_bumps_permission_version(self) -> None:
        """分配成功后权限版本 +1（一次）。"""
        role = await self.create_role(suffix="a7")
        user = await self.create_user(suffix="a7")
        cache = MemoryCacheRegion()
        service = self._service(cache)
        key = permission_version_key(None)
        before = _int_of(cache.get(key))

        await service.assign_users(int(role.id), ConcurrentStableList((int(user.id),)), tenant_id=None)

        assert _int_of(cache.get(key)) == before + 1

    async def test_assign_without_change_keeps_version(self) -> None:
        """重复分配（无变更）不再递增版本。"""
        role = await self.create_role(suffix="a8")
        user = await self.create_user(suffix="a8")
        cache = MemoryCacheRegion()
        service = self._service(cache)
        await service.assign_users(int(role.id), ConcurrentStableList((int(user.id),)), tenant_id=None)
        key = permission_version_key(None)
        settled = _int_of(cache.get(key))

        await service.assign_users(int(role.id), ConcurrentStableList((int(user.id),)), tenant_id=None)

        assert _int_of(cache.get(key)) == settled

    async def test_unassign_hit_and_miss(self) -> None:
        """命中即软删并递增版本；未分配回假且不动版本；角色不存在 30041。"""
        role = await self.create_role(suffix="a9")
        user = await self.create_user(suffix="a9")
        cache = MemoryCacheRegion()
        service = self._service(cache)
        await service.assign_users(int(role.id), ConcurrentStableList((int(user.id),)), tenant_id=None)

        assert await service.unassign_user(int(role.id), int(user.id), tenant_id=None) is True
        assert await service.unassign_user(int(role.id), int(user.id), tenant_id=None) is False
        with pytest.raises(RoleNotFoundError):
            await service.unassign_user(_ABSENT_ID, int(user.id), tenant_id=None)
