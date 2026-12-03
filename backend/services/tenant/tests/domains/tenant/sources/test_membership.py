"""本地关系数据源（Kiwi 3403）：`sys_user_tenant` 的读写门面与登记。

本类是「关系能力域」的本地实现（其余服务走远端实现调本服务内部端点）：它每次操作自开平台库会话、
经服务层事务边界提交，因此用例必须先造租户再经它读写，并断言「关系真的落库了」。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ParamError, TenantNotFoundError
from bms_core.tenant.membership import LOCAL_TENANT_MEMBERSHIP_STORE
from bms_tenant.domains.tenant.sources.membership import (
    LocalTenantMembershipStore,
    register_local_tenant_membership_store,
)
from tests_support.service_cases import ServiceUnitCase, TenantDbCase
from tests_support.tenant import seed_membership, seed_tenant

pytestmark = pytest.mark.kiwi_id(3403)

_SOURCE = "admin_create"
_DISABLED = "disabled"


class _StoreCase(TenantDbCase):
    """关系数据源用例共用：数据源实例与归属 / 目标租户。"""

    store: LocalTenantMembershipStore
    owner_id: int
    target_id: int
    actor_id: int

    async def setup_layer(self) -> None:
        """开共享库真引擎后构造数据源，并造两条本用例租户（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.store = LocalTenantMembershipStore(self.engines)
        owner = await seed_tenant(self.session, code=self.ns.code("own"))
        target = await seed_tenant(self.session, code=self.ns.code("tgt"))
        await self.session.commit()
        self.owner_id = int(owner.id)
        self.target_id = int(target.id)
        self.actor_id = int(self.ns.prefix[2:], 16) * 10 + 1


class TestEnsureAndList(_StoreCase):
    """建立关系后可见、幂等重放不新增行。"""

    async def test_ensure_then_list(self) -> None:
        """建立关系返回目标条目，清单读得到且来源正确。"""
        target = await self.store.ensure(
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
        )

        assert target.tenant_id == self.target_id
        assert target.code == self.ns.code("tgt")
        assert target.source == _SOURCE

        targets = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)
        assert [item.tenant_id for item in targets] == [self.target_id]

    async def test_ensure_is_idempotent(self) -> None:
        """重复建立同一关系不新增行（唯一键命中即复用）。"""
        for _ in range(2):
            await self.store.ensure(
                tenant_id=self.owner_id,
                user_id=self.actor_id,
                target_tenant_id=self.target_id,
                source=_SOURCE,
            )

        targets = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)

        assert len(targets) == 1

    async def test_ensure_revives_disabled_row(self) -> None:
        """已回收的行再次建立即复活（保留行可再启）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=_DISABLED,
        )
        await self.session.commit()

        await self.store.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )

        targets = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)
        assert [item.tenant_id for item in targets] == [self.target_id]

    async def test_ensure_rejects_illegal_source(self) -> None:
        """来源不在取值集合内即参数错误（10001）。"""
        with pytest.raises(ParamError):
            await self.store.ensure(
                tenant_id=self.owner_id,
                user_id=self.actor_id,
                target_tenant_id=self.target_id,
                source="unknown",
            )

    async def test_ensure_unknown_target_raises(self) -> None:
        """目标租户不存在时 404（不得建出指向空气的关系行）。"""
        with pytest.raises(TenantNotFoundError):
            await self.store.ensure(
                tenant_id=self.owner_id,
                user_id=self.actor_id,
                target_tenant_id=self.target_id + 1,
                source=_SOURCE,
            )

    async def test_include_disabled_lists_revoked_rows(self) -> None:
        """带 `include_disabled` 能读到已回收行（读路径自愈判据依赖它）。"""
        await seed_membership(
            self.session,
            tenant_id=self.owner_id,
            user_id=self.actor_id,
            target_tenant_id=self.target_id,
            source=_SOURCE,
            status=_DISABLED,
        )
        await self.session.commit()

        strict = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)
        loose = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True)

        assert list(strict) == []
        assert [item.status for item in loose] == [_DISABLED]


class TestRevoke(_StoreCase):
    """回收单个目标与回收全部（幂等）。"""

    async def test_revoke_single_target(self) -> None:
        """回收后有效清单为空，含停用清单可见该行。"""
        await self.store.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )

        await self.store.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)

        assert list(await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)) == []
        revoked = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True)
        assert [item.status for item in revoked] == [_DISABLED]

    async def test_revoke_is_idempotent(self) -> None:
        """重复回收不抛错（无行 / 已停用都是空操作）。"""
        await self.store.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)
        await self.store.ensure(
            tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id, source=_SOURCE
        )
        await self.store.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)
        await self.store.revoke(tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=self.target_id)

        assert list(await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)) == []

    async def test_revoke_all_targets(self) -> None:
        """回收全部：该用户所有关系都置停用。"""
        other = await seed_tenant(self.session, code=self.ns.code("tgt2"))
        await self.session.commit()
        for target in (self.target_id, int(other.id)):
            await self.store.ensure(
                tenant_id=self.owner_id, user_id=self.actor_id, target_tenant_id=target, source=_SOURCE
            )

        await self.store.revoke_all(tenant_id=self.owner_id, user_id=self.actor_id)

        assert list(await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id)) == []
        revoked = await self.store.list_targets(tenant_id=self.owner_id, user_id=self.actor_id, include_disabled=True)
        assert len(revoked) == 2


class TestRegistration(ServiceUnitCase):
    """实现登记（本服务导入时登记一次，幂等）。"""

    def test_register_is_idempotent(self) -> None:
        """重复登记不抛错且实现名固定为 `local`。"""
        register_local_tenant_membership_store()
        register_local_tenant_membership_store()

        assert LOCAL_TENANT_MEMBERSHIP_STORE == "local"
