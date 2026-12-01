# pyright: reportPrivateUsage=false
"""三权分立（Kiwi 3161）：互斥、`role` 业务归属、审计管理员只读与防自锁。

`services/separation.py` 的判定要素分散在**两个库**：角色与分配在租户库、`role` / `log` 业务权限码
在平台库（`sys_business` ⋈ `sys_permission`），故本用例用双库会话层。操作人上下文经
`set_current_user_id` 显式进出（用例收尾复位，不污染同 worker 后继用例）。

文件头关掉 `reportPrivateUsage`：`_role_types_of` / `_separation_types_of` 是私有派生口径，
「排除目标角色」「只留三权参与类型」两条不变量只有直测才能锁住。
"""

from __future__ import annotations

import pytest

from bms_core.audit.base import FieldChange
from bms_core.audit.null import NullAuditCapturer
from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import RoleSeparationConflictError, UserSeparationConflictError
from bms_core.events.base import EventEnvelope
from bms_core.models.platform.role import ROLE_TYPE_AUDIT, ROLE_TYPE_SECURITY, ROLE_TYPE_SYSTEM
from bms_platform.domains.role.dto import RoleSummary
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.separation import (
    LOG_BUSINESS_CODE,
    ROLE_BUSINESS_CODE,
    RoleBusinessPermissions,
    SeparationGuard,
)
from tests_support.cases import PlatformDualDbCase
from tests_support.role import ensure_business

pytestmark = pytest.mark.kiwi_id(3161)


class _RecordingAudit(NullAuditCapturer):
    """记录型审计捕获器：保留拒绝事件的表名与字段。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化空记录清单."""
        self.tables: ConcurrentStableList[str] = ConcurrentStableList()

    def capture(
        self,
        *,
        table: str,
        model_id: int,
        changes: ConcurrentStableList[FieldChange],
        actor: int | None = None,
    ) -> EventEnvelope:
        """记录表名后走占位实现。

        Args:
            table: 逻辑表名。
            model_id: 记录主键。
            changes: 字段变更。
            actor: 操作人。

        Returns:
            EventEnvelope: 占位信封。
        """
        self.tables.add(table)
        return super().capture(table=table, model_id=model_id, changes=changes, actor=actor)


class TestRoleBusinessPermissions(PlatformDualDbCase):
    """`role` / `log` 业务权限码读取器。"""

    async def test_returns_ids_of_named_business(self) -> None:
        """按业务码取权限码主键集合（包含本用例造的那一个）。"""
        business_id = await self.create_business(suffix="sep-biz")
        permission_id = await self.create_permission_code(business_id=business_id)
        reader = RoleBusinessPermissions(self.platform_session)

        ids = await reader.permission_ids_of(self.ns.code("sep-biz"))

        assert permission_id in ids

    async def test_absent_business_returns_empty(self) -> None:
        """业务码缺失时回空集（不报错）。"""
        reader = RoleBusinessPermissions(self.platform_session)

        assert not await reader.permission_ids_of(self.ns.code("sep-absent"))

    async def test_role_business_helper(self) -> None:
        """`permission_ids()` 等价于按 `role` 业务码取（共享库只做包含性断言）。"""
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)

        assert permission_id in await RoleBusinessPermissions(self.platform_session).permission_ids()


async def _role_business(case: PlatformDualDbCase) -> int:
    """取 `role` 业务码主键（种子码复用首行）。

    Args:
        case: 双库用例实例。

    Returns:
        int: 业务码主键。
    """
    return await ensure_business(case.platform_session, code=ROLE_BUSINESS_CODE)


class TestSeparationGuardOperator(PlatformDualDbCase):
    """操作人侧护栏（系统 / 审计管理员不得写角色域）。"""

    def _guard(self, audit: NullAuditCapturer | None = None) -> SeparationGuard:
        """构造校验器（不带业务权限码读取器）。

        Args:
            audit: 审计捕获器。

        Returns:
            SeparationGuard: 校验器。
        """
        return SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
            audit=audit,
        )

    async def test_no_actor_passes(self) -> None:
        """无操作人上下文（内部通道 / 平台层）放行。"""
        await self._guard().ensure_role_domain_operator()

    async def test_plain_user_passes(self) -> None:
        """操作人无任何角色时放行。"""
        user = await self.create_user(suffix="op1")
        token = set_current_user_id(int(user.id))
        try:
            await self._guard().ensure_role_domain_operator()
        finally:
            reset_current_user_id(token)

    async def test_system_admin_without_security_is_rejected(self) -> None:
        """系统管理员且非安全管理员 → 拒（30048），并留痕。"""
        user = await self.create_user(suffix="op2")
        role = await self.create_role(suffix="op2", role_type=ROLE_TYPE_SYSTEM)
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        audit = _RecordingAudit()
        token = set_current_user_id(int(user.id))
        try:
            with pytest.raises(RoleSeparationConflictError):
                await self._guard(audit).ensure_role_domain_operator()
        finally:
            reset_current_user_id(token)

        assert list(audit.tables) == ["sys_role"]

    async def test_audit_admin_without_security_is_rejected(self) -> None:
        """审计管理员且非安全管理员 → 拒（30048）。"""
        user = await self.create_user(suffix="op3")
        role = await self.create_role(suffix="op3", role_type=ROLE_TYPE_AUDIT)
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        token = set_current_user_id(int(user.id))
        try:
            with pytest.raises(RoleSeparationConflictError):
                await self._guard().ensure_role_domain_operator()
        finally:
            reset_current_user_id(token)

    async def test_system_admin_with_security_passes(self) -> None:
        """同时持安全管理员时放行（角色域操作人装配口径）。"""
        user = await self.create_user(suffix="op4")
        system = await self.create_role(suffix="op4s", role_type=ROLE_TYPE_SYSTEM)
        security = await self.create_role(suffix="op4c", role_type=ROLE_TYPE_SECURITY)
        await self.create_user_role(role_id=int(system.id), user_id=int(user.id))
        await self.create_user_role(role_id=int(security.id), user_id=int(user.id))
        token = set_current_user_id(int(user.id))
        try:
            await self._guard().ensure_role_domain_operator()
        finally:
            reset_current_user_id(token)


class TestSeparationGuardExclusive(PlatformDualDbCase):
    """分配路径的两类互斥判定。"""

    def _guard(self) -> SeparationGuard:
        """构造校验器。

        Returns:
            SeparationGuard: 校验器。
        """
        return SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
        )

    async def test_grant_exclusive_skips_custom_role(self) -> None:
        """目标角色不是三权类型时直接放行。"""
        role = await self.create_role(suffix="ex1")
        user = await self.create_user(suffix="ex1")

        await self._guard().ensure_role_grant_exclusive(role=role, user_ids=ConcurrentStableList((int(user.id),)))

    async def test_grant_exclusive_rejects_other_admin_type(self) -> None:
        """用户已持另一类内置管理员 → 拒（30010）。"""
        user = await self.create_user(suffix="ex2")
        held = await self.create_role(suffix="ex2a", role_type=ROLE_TYPE_AUDIT)
        target = await self.create_role(suffix="ex2s", role_type=ROLE_TYPE_SYSTEM)
        await self.create_user_role(role_id=int(held.id), user_id=int(user.id))

        with pytest.raises(UserSeparationConflictError):
            await self._guard().ensure_role_grant_exclusive(role=target, user_ids=ConcurrentStableList((int(user.id),)))

    async def test_grant_exclusive_allows_same_type(self) -> None:
        """用户已持同类型管理员时放行（同类不互斥）。"""
        user = await self.create_user(suffix="ex3")
        held = await self.create_role(suffix="ex3a", role_type=ROLE_TYPE_SYSTEM)
        target = await self.create_role(suffix="ex3b", role_type=ROLE_TYPE_SYSTEM)
        await self.create_user_role(role_id=int(held.id), user_id=int(user.id))

        await self._guard().ensure_role_grant_exclusive(role=target, user_ids=ConcurrentStableList((int(user.id),)))

    async def test_user_roles_exclusive_rejects_two_types(self) -> None:
        """目标集合含两类内置管理员 → 拒（30010），并留痕。"""
        user = await self.create_user(suffix="ex4")
        first = await self.create_role(suffix="ex4a", role_type=ROLE_TYPE_SYSTEM)
        second = await self.create_role(suffix="ex4b", role_type=ROLE_TYPE_AUDIT)
        audit = _RecordingAudit()
        guard = SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
            audit=audit,
        )

        with pytest.raises(UserSeparationConflictError):
            await guard.ensure_user_roles_exclusive(
                user_ids=ConcurrentStableList((int(user.id),)),
                roles=ConcurrentStableList((RoleSummary.from_model(first), RoleSummary.from_model(second))),
            )

        assert list(audit.tables) == ["sys_user_role"]

    async def test_user_roles_exclusive_allows_single_type(self) -> None:
        """只含一类（或零类）时放行。"""
        role = await self.create_role(suffix="ex5", role_type=ROLE_TYPE_SYSTEM)
        guard = self._guard()

        await guard.ensure_user_roles_exclusive(
            user_ids=ConcurrentStableList(),
            roles=ConcurrentStableList((RoleSummary.from_model(role),)),
        )
        await guard.ensure_user_roles_exclusive(user_ids=ConcurrentStableList(), roles=ConcurrentStableList())


class TestSeparationGuardGrantScope(PlatformDualDbCase):
    """授权路径：`role` 业务归属、审计管理员只读与防自锁。"""

    def _guard(self, audit: NullAuditCapturer | None = None) -> SeparationGuard:
        """构造带业务权限码读取器的校验器。

        Args:
            audit: 审计捕获器。

        Returns:
            SeparationGuard: 校验器。
        """
        return SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
            business_permissions=RoleBusinessPermissions(self.platform_session),
            audit=audit,
        )

    async def test_role_business_grant_to_custom_is_rejected(self) -> None:
        """`role` 业务权限码授予自定义角色 → 拒（30048）。"""
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)
        role = await self.create_role(suffix="gs1")

        with pytest.raises(RoleSeparationConflictError):
            await self._guard().ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({permission_id}))

    async def test_role_business_grant_to_security_passes(self) -> None:
        """`role` 业务权限码授予安全管理员角色 → 放行。"""
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)
        role = await self.create_role(suffix="gs2", role_type=ROLE_TYPE_SECURITY)

        await self._guard().ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({permission_id}))

    async def test_audit_admin_rejects_other_business(self) -> None:
        """审计管理员被授予 `log` 以外的权限码 → 拒（30048），并留痕。"""
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)
        role = await self.create_role(suffix="gs3", role_type=ROLE_TYPE_AUDIT)
        audit = _RecordingAudit()

        with pytest.raises(RoleSeparationConflictError):
            await self._guard(audit).ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({permission_id}))

        assert "sys_role_permission" in list(audit.tables)

    async def test_audit_admin_rejects_other_non_role_business(self) -> None:
        """审计管理员被授予「非 role、非 log」业务权限码 → 只读不变量拒绝（归属判定放行后）。"""
        business_id = await self.create_business(suffix="sep-other")
        permission_id = await self.create_permission_code(business_id=business_id)
        role = await self.create_role(suffix="gs11", role_type=ROLE_TYPE_AUDIT)

        with pytest.raises(RoleSeparationConflictError):
            await self._guard().ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({permission_id}))

    async def test_role_business_grant_to_non_security_is_rejected(self) -> None:
        """`role` 业务权限码授予系统管理员角色同样拒（归属只认安全管理员）。"""
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)
        role = await self.create_role(suffix="gs12", role_type=ROLE_TYPE_SYSTEM)

        with pytest.raises(RoleSeparationConflictError):
            await self._guard().ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({permission_id}))

    async def test_audit_admin_without_permissions_passes(self) -> None:
        """审计管理员授权集合为空时放行（无越界）。"""
        role = await self.create_role(suffix="gs4", role_type=ROLE_TYPE_AUDIT)

        await self._guard().ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet())

    async def test_audit_admin_without_reader_passes(self) -> None:
        """未注入业务权限码读取器时不做归属与只读判定。"""
        role = await self.create_role(suffix="gs5", role_type=ROLE_TYPE_AUDIT)
        guard = SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
        )

        await guard.ensure_grant_scope(role=role, permission_ids=ConcurrentStableSet({1}))

    async def test_log_readonly_allows_log_business(self) -> None:
        """审计管理员只持 `log` 业务权限码时放行（白名单内）。"""
        log_business = await ensure_business(self.platform_session, code=LOG_BUSINESS_CODE)
        log_permission = await self.create_permission_code(business_id=log_business)
        role = await self.create_role(suffix="gs6", role_type=ROLE_TYPE_AUDIT)

        await self._guard().ensure_audit_admin_readonly(role=role, permission_ids=ConcurrentStableSet({log_permission}))
        assert LOG_BUSINESS_CODE == "log"

    async def test_self_lock_is_rejected(self) -> None:
        """不得修改自身所属的内置管理员角色授权（防自锁 30048）。"""
        user = await self.create_user(suffix="gs7")
        role = await self.create_role(suffix="gs7", role_type=ROLE_TYPE_SYSTEM)
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        token = set_current_user_id(int(user.id))
        try:
            with pytest.raises(RoleSeparationConflictError):
                await self._guard().ensure_not_self_lock(role=role)
        finally:
            reset_current_user_id(token)

    async def test_self_lock_skips_other_roles(self) -> None:
        """目标角色不属操作人、或类型非三权时放行。"""
        user = await self.create_user(suffix="gs8")
        other = await self.create_role(suffix="gs8a", role_type=ROLE_TYPE_SYSTEM)
        own_custom = await self.create_role(suffix="gs8b")
        await self.create_user_role(role_id=int(own_custom.id), user_id=int(user.id))
        token = set_current_user_id(int(user.id))
        try:
            guard = self._guard()
            await guard.ensure_not_self_lock(role=other)
            await guard.ensure_not_self_lock(role=own_custom)
        finally:
            reset_current_user_id(token)

    async def test_self_lock_without_actor_passes(self) -> None:
        """无操作人上下文时不做防自锁判定。"""
        role = await self.create_role(suffix="gs9", role_type=ROLE_TYPE_SYSTEM)

        await self._guard().ensure_not_self_lock(role=role)

    async def test_audit_reject_skipped_without_capturer(self) -> None:
        """无审计捕获器时拒绝仍生效、只是不留痕。"""
        role = await self.create_role(suffix="gs10")
        business_id = await _role_business(self)
        permission_id = await self.create_permission_code(business_id=business_id)

        with pytest.raises(RoleSeparationConflictError):
            await self._guard(audit=None).ensure_grant_scope(
                role=role, permission_ids=ConcurrentStableSet({permission_id})
            )


class TestSeparationRoleTypes(PlatformDualDbCase):
    """角色类型集合的派生（直接与排除两态）。"""

    async def test_role_types_of_user(self) -> None:
        """取用户全部未软删角色的类型集合。"""
        user = await self.create_user(suffix="rt1")
        system = await self.create_role(suffix="rt1a", role_type=ROLE_TYPE_SYSTEM)
        custom = await self.create_role(suffix="rt1b")
        await self.create_user_role(role_id=int(system.id), user_id=int(user.id))
        await self.create_user_role(role_id=int(custom.id), user_id=int(user.id))
        guard = SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
        )

        types = await guard._role_types_of(int(user.id))

        assert set(types) == {ROLE_TYPE_SYSTEM, "custom"}

    async def test_separation_types_excludes_target_role(self) -> None:
        """增量分配判定排除本次目标角色，只留三权参与类型。"""
        user = await self.create_user(suffix="rt2")
        target = await self.create_role(suffix="rt2s", role_type=ROLE_TYPE_SYSTEM)
        other = await self.create_role(suffix="rt2a", role_type=ROLE_TYPE_AUDIT)
        custom = await self.create_role(suffix="rt2c")
        for role in (target, other, custom):
            await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        guard = SeparationGuard(
            roles=RoleRepository(self.session),
            user_roles=UserRoleRepository(self.session),
        )

        types = await guard._separation_types_of(int(user.id), exclude_role_id=int(target.id))

        assert set(types) == {ROLE_TYPE_AUDIT}
