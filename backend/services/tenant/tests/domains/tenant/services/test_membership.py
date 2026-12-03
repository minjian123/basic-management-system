"""租户关系服务（Kiwi 3396）：幂等建立 / 复活 / 回收 / 待办对账。

写操作走 `UnitOfWork` 单事务（探测与写同事务）：源取值非法、目标租户不存在都必须**整笔回滚**，
否则会留下指向空气的关系行；回收是置 `disabled`（保留行可再启），不是删行。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError, TenantNotFoundError
from bms_core.models.tenant.user_tenant import SysUserTenant
from bms_tenant.domains.tenant.repositories.tenant_membership import (
    ACTIVE_MEMBERSHIP_STATUS,
    TenantMembershipRepository,
)
from bms_tenant.domains.tenant.services.membership import (
    DISABLED_MEMBERSHIP_STATUS,
    SELF_HEAL_SOURCE,
    TenantMembershipService,
)
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_membership, seed_tenant

pytestmark = pytest.mark.kiwi_id(3396)

_SOURCE = "admin_create"


class _ServiceCase(TenantDbCase):
    """关系服务用例共用：仓储 / 服务实例与归属、目标租户、用户主键。"""

    repo: TenantMembershipRepository
    service: TenantMembershipService
    owner_id: int
    target_id: int
    actor_id: int

    async def setup_layer(self) -> None:
        """开会话后造两个租户并构造服务（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = TenantMembershipRepository(self.session)
        self.service = TenantMembershipService(self.repo, self.uow)
        owner = await seed_tenant(self.session, code=self.ns.code("own"))
        target = await seed_tenant(self.session, code=self.ns.code("tgt"))
        await self.session.commit()
        self.owner_id = int(owner.id)
        self.target_id = int(target.id)
        self.actor_id = int(self.ns.prefix[2:], 16) * 10 + 1

    async def rows(self) -> ConcurrentStableList[SysUserTenant]:
        """取本用户的关系行（读侧断言用）。

        Returns:
            ConcurrentStableList[SysUserTenant]: 关系行。
        """
        return ConcurrentStableList(await self.repo.list_rows(tenant_id=self.owner_id, user_id=self.actor_id))


class TestEnsure(_ServiceCase):
    """建立 / 复活 / 非法来源 / 目标不存在。"""

    async def test_ensure_creates_and_returns_target(self) -> None:
        """首次建立落一行，返回目标条目（编码 / 名称 / 来源）。"""
        target = await self.service.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )

        assert target.tenant_id == self.target_id
        assert target.code == self.ns.code("tgt")
        assert target.source == _SOURCE
        assert len(await self.rows()) == 1

    async def test_ensure_is_idempotent(self) -> None:
        """重复建立不新增行、状态保持启用。"""
        for _ in range(2):
            repeat = await self.service.ensure(
                tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
            )
            assert repeat.status == ACTIVE_MEMBERSHIP_STATUS

        assert len(await self.rows()) == 1

    async def test_ensure_revives_disabled_row(self) -> None:
        """已回收行再次建立即复活（保留行、不新增）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=DISABLED_MEMBERSHIP_STATUS,
        )
        await self.session.commit()

        await self.service.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )

        rows = await self.rows()
        assert len(rows) == 1
        assert rows[0].status == ACTIVE_MEMBERSHIP_STATUS

    async def test_ensure_rejects_unknown_source(self) -> None:
        """来源不在取值集合内即 10001，且不落行（校验先于事务）。"""
        with pytest.raises(ParamError):
            await self.service.ensure(
                tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source="unknown"
            )

        assert list(await self.rows()) == []

    async def test_ensure_rolls_back_when_target_missing(self) -> None:
        """目标租户不存在即 404，且**整笔回滚**——不留指向空气的关系行。"""
        with pytest.raises(TenantNotFoundError):
            await self.service.ensure(
                tenant_id=self.owner_id,
                user_id=self.actor_id,
                target_tenant_id=self.target_id + 1,
                source=_SOURCE,
            )

        assert list(await self.rows()) == []

    async def test_ensure_accepts_self_heal_source(self) -> None:
        """自愈来源合法（读路径兜底补建自有租户关系用）。"""
        target = await self.service.ensure(
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.owner_id,
            source=SELF_HEAL_SOURCE,
        )

        assert target.tenant_id == self.owner_id
        assert target.source == SELF_HEAL_SOURCE


class TestRevoke(_ServiceCase):
    """回收（幂等、保留行）。"""

    async def test_revoke_marks_disabled(self) -> None:
        """回收置停用，有效清单为空、停用清单可见。"""
        await self.service.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )

        await self.service.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)

        active = await self.service.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)
        all_rows = await self.service.list_targets(
            tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True
        )
        assert list(active) == []
        assert [item.status for item in all_rows] == [DISABLED_MEMBERSHIP_STATUS]

    async def test_revoke_absent_row_is_noop(self) -> None:
        """回收不存在的行不抛错（幂等）。"""
        await self.service.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)

        assert list(await self.rows()) == []

    async def test_revoke_all_disables_every_row(self) -> None:
        """回收全部：该用户所有关系都置停用，已停用的不重复处理。"""
        other = await seed_tenant(self.session, code=self.ns.code("tgt2"))
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=DISABLED_MEMBERSHIP_STATUS,
        )
        await self.session.commit()
        await self.service.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=int(other.id), source=_SOURCE
        )

        await self.service.revoke_all(tenant_id=self.owner_id, user_id=self.actor_id)

        all_rows = await self.service.list_targets(
            tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True
        )
        assert [item.status for item in all_rows] == [DISABLED_MEMBERSHIP_STATUS, DISABLED_MEMBERSHIP_STATUS]
        assert list(await self.service.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)) == []


class TestReconcile(_ServiceCase):
    """对账巡检：缺行与悬空行。"""

    async def test_reconcile_reports_missing_and_dangling(self) -> None:
        """自有租户关系缺失的用户进 `missing`；不在名单里的用户进 `dangling`。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.owner_id,
            source=_SOURCE,
        )
        other_user = self.actor_id + 1
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=other_user,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()

        report = await self.service.reconcile(tenant_id=self.owner_id, user_ids=ConcurrentStableList([self.actor_id]))

        assert list(report.missing) == []
        assert list(report.dangling) == [other_user]

    async def test_reconcile_flags_missing_self_rows(self) -> None:
        """只在其他租户有关系（无自有租户行）的用户进 `missing`。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()

        report = await self.service.reconcile(tenant_id=self.owner_id, user_ids=ConcurrentStableList([self.actor_id]))

        assert list(report.missing) == [self.actor_id]
        assert list(report.dangling) == []
