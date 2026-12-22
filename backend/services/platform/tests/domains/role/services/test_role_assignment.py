"""角色分配端口（Kiwi 3159）：`RoleAssignmentPort` 的读绑定与全量覆盖写。

`services/role_assignment.py` 把「用户 × 角色」的写收敛在本域（`set_user_roles` 一个语义接口），
事务边界由调用方传入的会话决定；三权互斥经注入的 `SeparationPort` 前置校验。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import RoleNotFoundError, UserSeparationConflictError
from bms_core.models.platform.role import ROLE_TYPE_AUDIT, ROLE_TYPE_SYSTEM, SysUserRole
from bms_platform.domains.role.dto import RoleSummary
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.role_assignment import RoleAssignmentService, dedupe
from bms_platform.domains.role.services.separation import SeparationGuard
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3159)

_ABSENT_ID = 9_000_000_000_000_000_001


class TestDedupe(PlatformTenantDbCase):
    """入参去重（保持首次出现序）。"""

    async def test_keeps_first_occurrence_order(self) -> None:
        """重复主键只保留首次出现位置。"""
        assert list(dedupe(ConcurrentStableList((3, 1, 3, 2, 1)))) == [3, 1, 2]

    async def test_empty_input(self) -> None:
        """空清单回空。"""
        assert not dedupe(ConcurrentStableList())


class TestRoleAssignmentService(PlatformTenantDbCase):
    """读绑定与全量覆盖。"""

    def _service(self, *, with_guard: bool = False) -> RoleAssignmentService:
        """构造分配端口实现。

        Args:
            with_guard: 是否注入三权分立校验器。

        Returns:
            RoleAssignmentService: 服务实例。
        """
        guard = (
            SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if with_guard
            else None
        )
        return RoleAssignmentService(self.session, guard=guard)

    async def test_reads_role_ids_and_count(self) -> None:
        """按用户读角色主键与分配行数。"""
        user = await self.create_user(suffix="p1")
        role = await self.create_role(suffix="p1")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        service = self._service()

        assert await service.list_role_ids_of_user(int(user.id)) == [int(role.id)]
        assert await service.count_by_user(int(user.id)) == 1

    async def test_list_user_ids_of_role(self) -> None:
        """按角色读直接用户主键（不含软删除、按主键升序）。"""
        role = await self.create_role(suffix="p-role-users")
        other_role = await self.create_role(suffix="p-role-users-other")
        first = await self.create_user(suffix="p-role-users-a")
        second = await self.create_user(suffix="p-role-users-b")
        outsider = await self.create_user(suffix="p-role-users-c")
        await self.create_user_role(role_id=int(role.id), user_id=int(first.id))
        await self.create_user_role(role_id=int(role.id), user_id=int(second.id))
        await self.create_user_role(role_id=int(other_role.id), user_id=int(outsider.id))
        service = self._service()

        user_ids = await service.list_user_ids_of_role(int(role.id))

        assert sorted(user_ids) == sorted((int(first.id), int(second.id)))
        assert await service.list_user_ids_of_role(_ABSENT_ID) == []

    async def test_list_roles_of_user_empty_then_filled(self) -> None:
        """无绑定时回空（不查角色表），有绑定时按主键升序回摘要。"""
        user = await self.create_user(suffix="p2")
        service = self._service()

        assert not await service.list_roles_of_user(int(user.id))

        role = await self.create_role(suffix="p2")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        rows = await service.list_roles_of_user(int(user.id))

        assert [row.id for row in rows] == [int(role.id)]
        assert isinstance(rows[0], RoleSummary)

    async def test_set_user_roles_rejects_missing_role(self) -> None:
        """目标角色不存在（30041）。"""
        user = await self.create_user(suffix="p3")

        with pytest.raises(RoleNotFoundError):
            await self._service().set_user_roles(int(user.id), ConcurrentStableList((_ABSENT_ID,)))

    async def test_set_user_roles_overwrites_and_restores(self) -> None:
        """全量覆盖：集合外软删、集合内恢复历史行、其余新建。"""
        user = await self.create_user(suffix="p4")
        keep = await self.create_role(suffix="p4a")
        drop = await self.create_role(suffix="p4b")
        service = self._service()
        original_keep = await self.create_user_role(role_id=int(keep.id), user_id=int(user.id))
        await self.create_user_role(role_id=int(drop.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        rows = await service.set_user_roles(int(user.id), ConcurrentStableList((int(keep.id), int(keep.id))))

        assert [row.id for row in rows] == [int(keep.id)]
        assert await repository.list_role_ids_by_user(int(user.id)) == [int(keep.id)]
        restored = await self.session.get(SysUserRole, original_keep.id, populate_existing=True)
        assert restored is not None and restored.deleted_at is None

        cleared = await service.set_user_roles(int(user.id), ConcurrentStableList())

        assert not cleared
        assert await repository.list_role_ids_by_user(int(user.id)) == []

    async def test_set_user_roles_creates_new_assignment(self) -> None:
        """集合内用户未有的角色直接新建绑定。"""
        user = await self.create_user(suffix="p5")
        role = await self.create_role(suffix="p5")

        rows = await self._service().set_user_roles(int(user.id), ConcurrentStableList((int(role.id),)))

        assert [row.id for row in rows] == [int(role.id)]
        assert await UserRoleRepository(self.session).count_by_user(int(user.id)) == 1

    async def test_set_user_roles_restores_deleted_row(self) -> None:
        """集合内含历史软删行时恢复原行（不新增行）。"""
        user = await self.create_user(suffix="p8")
        role = await self.create_role(suffix="p8")
        user_id = int(user.id)
        role_id = int(role.id)
        repository = UserRoleRepository(self.session)
        created = await self.create_user_role(role_id=role_id, user_id=user_id)
        created_id = int(created.id)
        created.soft_delete()
        await self.session.commit()

        rows = await self._service().set_user_roles(user_id, ConcurrentStableList((role_id,)))

        assert [row.id for row in rows] == [role_id]
        assert await repository.count_by_user(user_id) == 1
        restored = await self.session.get(SysUserRole, created_id, populate_existing=True)
        assert restored is not None and restored.deleted_at is None

    async def test_set_user_roles_rejects_two_builtin_admins(self) -> None:
        """目标集合同时含系统与审计管理员时被三权校验拒绝（30010）。"""
        user = await self.create_user(suffix="p6")
        system = await self.create_role(suffix="p6s", role_type=ROLE_TYPE_SYSTEM)
        audit = await self.create_role(suffix="p6a", role_type=ROLE_TYPE_AUDIT)

        with pytest.raises(UserSeparationConflictError):
            await self._service(with_guard=True).set_user_roles(
                int(user.id), ConcurrentStableList((int(system.id), int(audit.id)))
            )

    async def test_set_user_roles_without_guard_allows_builtin_pair(self) -> None:
        """未注入校验器时不做互斥判定（全局事务分支的口径）。"""
        user = await self.create_user(suffix="p7")
        system = await self.create_role(suffix="p7s", role_type=ROLE_TYPE_SYSTEM)
        audit = await self.create_role(suffix="p7a", role_type=ROLE_TYPE_AUDIT)

        rows = await self._service().set_user_roles(int(user.id), ConcurrentStableList((int(system.id), int(audit.id))))

        assert len(rows) == 2
