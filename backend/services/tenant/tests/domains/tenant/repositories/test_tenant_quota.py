"""租户配额仓储（Kiwi 3401）：`sys_tenant_quota` 的读、限额更新与原子占用 / 释放。

占用是**单语句条件更新**（`used + amount <= limit`）——写成「先读后写」会在并发下超卖；释放下限 0
也要在库里做（算术在 Python 侧做会留下负数用量）。两条都用真库验证。
"""

from __future__ import annotations

import pytest

from bms_tenant.domains.tenant.repositories.tenant_quota import TenantQuotaRepository
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_tenant, seed_tenant_quota

pytestmark = pytest.mark.kiwi_id(3401)

_USER_COUNT = "user_count"
_STORAGE = "storage_bytes"


class _QuotaCase(TenantDbCase):
    """配额仓储用例共用：仓储实例与一个本用例的租户主键。"""

    repo: TenantQuotaRepository
    tenant_id: int

    async def setup_layer(self) -> None:
        """开会话后造一条本用例租户并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = TenantQuotaRepository(self.session)
        row = await seed_tenant(self.session, code=self.ns.code("q"))
        await self.session.commit()
        self.tenant_id = int(row.id)


class TestReads(_QuotaCase):
    """清单读与单维度读。"""

    async def test_list_sorted_by_quota_key(self) -> None:
        """清单按维度升序返回，只含本租户未软删的行。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=10)
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_STORAGE, limit_value=1024)
        await self.session.commit()

        rows = await self.repo.list_by_tenant(self.tenant_id)

        assert [row.quota_key for row in rows] == [_STORAGE, _USER_COUNT]

    async def test_get_returns_none_when_absent(self) -> None:
        """未配置的维度返回 None（调用方据此判「不限制」）。"""
        assert await self.repo.get(self.tenant_id, _USER_COUNT) is None

    async def test_get_ignores_soft_deleted_row(self) -> None:
        """软删的配额行不可见（避免已删配置继续限制租户）。"""
        row = await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=5)
        row.soft_delete()
        await self.session.commit()

        assert await self.repo.get(self.tenant_id, _USER_COUNT) is None


class TestEnsureAndUpdate(_QuotaCase):
    """默认值播种与限额更新。"""

    async def test_ensure_default_creates_then_reuses(self) -> None:
        """不存在则建（已用量 0）；已存在不改限额（幂等）。"""
        created = await self.repo.ensure_default(tenant_id=self.tenant_id, quota_key=_USER_COUNT, limit_value=10)
        await self.session.commit()
        again = await self.repo.ensure_default(tenant_id=self.tenant_id, quota_key=_USER_COUNT, limit_value=99)
        await self.session.commit()

        assert int(created.id) == int(again.id)
        assert int(again.limit_value) == 10
        assert int(again.used_value) == 0

    async def test_update_limit_keeps_used_value(self) -> None:
        """改限额不动已用量（用量是事实，限额是策略）。"""
        row = await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=10, used_value=3
        )
        await self.session.commit()

        await self.repo.update_limit(row, 20)
        await self.session.commit()

        assert int(row.limit_value) == 20
        assert int(row.used_value) == 3


class TestConsume(_QuotaCase):
    """原子占用。"""

    async def test_consume_increments_used(self) -> None:
        """条件满足时占用成功并累加用量。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=10)
        await self.session.commit()

        assert await self.repo.consume(tenant_id=self.tenant_id, quota_key=_USER_COUNT, amount=4) is True
        await self.session.commit()

        row = await self.repo.get(self.tenant_id, _USER_COUNT)
        assert row is not None
        assert int(row.used_value) == 4

    async def test_consume_rejects_over_limit(self) -> None:
        """超限时不写（条件更新命中 0 行），用量保持原值。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=5, used_value=5)
        await self.session.commit()

        assert await self.repo.consume(tenant_id=self.tenant_id, quota_key=_USER_COUNT, amount=1) is False
        await self.session.commit()

        row = await self.repo.get(self.tenant_id, _USER_COUNT)
        assert row is not None
        assert int(row.used_value) == 5

    async def test_consume_without_quota_row_is_false(self) -> None:
        """无配额行返回 False（「不限制」由服务层单独放行，仓储不臆造成功）。"""
        assert await self.repo.consume(tenant_id=self.tenant_id, quota_key=_STORAGE, amount=1) is False


class TestRelease(_QuotaCase):
    """释放用量（下限 0）。"""

    async def test_release_decrements(self) -> None:
        """释放正常扣减并返回新用量。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=10, used_value=5)
        await self.session.commit()

        remaining = await self.repo.release(tenant_id=self.tenant_id, quota_key=_USER_COUNT, amount=2)
        await self.session.commit()

        assert remaining == 3

    async def test_release_floors_at_zero(self) -> None:
        """释放量大于已用量时落到 0（库里做下限，不留负数）。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=_USER_COUNT, limit_value=10, used_value=1)
        await self.session.commit()

        remaining = await self.repo.release(tenant_id=self.tenant_id, quota_key=_USER_COUNT, amount=5)
        await self.session.commit()

        assert remaining == 0

    async def test_release_without_quota_row_is_zero(self) -> None:
        """无配额行时释放为空操作、返回 0。"""
        assert await self.repo.release(tenant_id=self.tenant_id, quota_key=_STORAGE, amount=3) == 0
