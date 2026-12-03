"""租户关系仓储（Kiwi 3399）：`sys_user_tenant` 的目标集合联查与状态回收。

关系表是「用户能看到哪些租户」的唯一来源：联查条件漏掉软删会让已注销租户继续出现在切换列表；
状态过滤写错会让已回收的关系继续放行。全部断言只用本用例自造的租户与用户主键。
"""

from __future__ import annotations

import pytest

from bms_tenant.domains.tenant.repositories.tenant_membership import (
    ACTIVE_MEMBERSHIP_STATUS,
    TenantMembershipRepository,
    to_target,
)
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_membership, seed_tenant

pytestmark = pytest.mark.kiwi_id(3399)

_DISABLED = "disabled"
_SOURCE = "admin_create"


class _MembershipCase(TenantDbCase):
    """关系仓储用例共用：仓储实例、归属租户与目标租户、用户主键。"""

    repo: TenantMembershipRepository
    owner_id: int
    target_id: int
    actor_id: int

    async def setup_layer(self) -> None:
        """开会话后造归属 / 目标两个租户并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = TenantMembershipRepository(self.session)
        owner = await seed_tenant(self.session, code=self.ns.code("own"))
        target = await seed_tenant(self.session, code=self.ns.code("tgt"))
        await self.session.commit()
        self.owner_id = int(owner.id)
        self.target_id = int(target.id)
        self.actor_id = self.actor_id_of(1)

    def actor_id_of(self, index: int) -> int:
        """按命名空间派生本用例的用户主键（同用例内多个用户按 `index` 区分）。

        Args:
            index: 用户序号（正整数）。

        Returns:
            int: 用户主键（雪花量级的十进制整数）。
        """
        return int(self.ns.prefix[2:], 16) * 10 + index


class TestReads(_MembershipCase):
    """目标集合联查（join `sys_tenant`）与单行读。"""

    async def test_list_targets_joins_tenant_and_filters_disabled(self) -> None:
        """有效关系返回目标租户元信息；`disabled` 行缺省不出现。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=_DISABLED,
        )
        await self.session.commit()

        targets = await self.repo.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)

        assert [(item.tenant_id, item.code, item.status) for item in targets] == [
            (self.target_id, self.ns.code("tgt"), ACTIVE_MEMBERSHIP_STATUS)
        ]

    async def test_list_targets_include_disabled(self) -> None:
        """带 `include_disabled` 时两种状态都返回（读路径自愈判据要用）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=_DISABLED,
        )
        await self.session.commit()

        strict = await self.repo.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)
        loose = await self.repo.list_targets(tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True)

        assert list(strict) == []
        assert [item.status for item in loose] == [_DISABLED]

    async def test_list_targets_skips_soft_deleted_tenant(self) -> None:
        """目标租户被软删后不再出现（注销租户不该还能被切换过去）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()
        tenant = await self.repo.target_tenant(self.target_id)
        assert tenant is not None
        tenant.soft_delete()
        await self.session.commit()

        assert list(await self.repo.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)) == []

    async def test_get_and_row_lists(self) -> None:
        """唯一键取行、按租户 / 按用户两种清单。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id_of(2),
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()

        row = await self.repo.get(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)
        by_tenant = await self.repo.list_tenant_rows(tenant_id=self.owner_id)
        by_user = await self.repo.list_rows(tenant_id=self.owner_id, user_id=self.actor_id)

        assert row is not None and row.source == _SOURCE
        assert len(by_tenant) == 2
        assert [int(item.user_id) for item in by_user] == [self.actor_id]

    async def test_get_absent_returns_none(self) -> None:
        """未建关系返回 None。"""
        assert (
            await self.repo.get(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id) is None
        )


class TestWrites(_MembershipCase):
    """建行与状态回收。"""

    async def test_create_then_set_status(self) -> None:
        """建行缺省启用；回收置 `disabled` 后仍可按唯一键取到（保留行可复活）。"""
        row = await self.repo.create(
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()
        assert row.status == ACTIVE_MEMBERSHIP_STATUS

        await self.repo.set_status(row, _DISABLED)
        await self.session.commit()

        fetched = await self.repo.get(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)
        assert fetched is not None
        assert fetched.status == _DISABLED

    async def test_target_tenant_absent_returns_none(self) -> None:
        """目标租户不存在（或已软删）时返回 None。"""
        assert await self.repo.target_tenant(self.target_id + 1) is None


class TestToTarget(_MembershipCase):
    """关系行 + 租户行 → 目标条目契约。"""

    async def test_to_target_copies_tenant_fields(self) -> None:
        """目标条目带回租户编码 / 名称 / 域名与关系来源 / 状态。"""
        row = await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )
        await self.session.commit()
        tenant = await self.repo.target_tenant(self.target_id)
        assert tenant is not None

        target = to_target(row, tenant)

        assert target.tenant_id == self.target_id
        assert target.code == self.ns.code("tgt")
        assert target.source == _SOURCE
        assert target.status == ACTIVE_MEMBERSHIP_STATUS
