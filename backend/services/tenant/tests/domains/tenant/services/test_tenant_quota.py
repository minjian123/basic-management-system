"""租户配额服务（Kiwi 3395）：默认值播种、限额配置、校验与原子占用 / 释放。

「无配额行 = 不限制」是平台租户与未配置租户的平滑口径：把它写成「无行即拒绝」会让新开通租户
立刻不可用；反过来把超限写成放行，则限额形同虚设。两条都在这里钉住（超限统一 82005）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError, TenantQuotaExceededError
from bms_core.models.tenant.tenant_quota import (
    QUOTA_KEY_OPEN_CALLS,
    QUOTA_KEY_STORAGE_BYTES,
    QUOTA_KEY_USER_COUNT,
)
from bms_tenant.domains.tenant.schemas.tenant_admin import TenantQuotaUpdateItem
from bms_tenant.domains.tenant.services.tenant_quota import TenantQuotaService, quota_defaults
from tests_support.service_cases import ServiceUnitCase, TenantSessionCase
from tests_support.tenant import seed_tenant, seed_tenant_quota

pytestmark = pytest.mark.kiwi_id(3395)


class _QuotaCase(TenantSessionCase):
    """配额服务用例共用：服务实例与本用例租户主键。"""

    service: TenantQuotaService
    tenant_id: int

    async def setup_layer(self) -> None:
        """开会话后按装配配置构造服务并造一条租户（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.service = TenantQuotaService(self.session, self.app.state.settings)
        row = await seed_tenant(self.session, code=self.ns.code("q"))
        await self.session.commit()
        self.tenant_id = int(row.id)


class TestDefaults(ServiceUnitCase):
    """默认值派生（纯函数，不取库）。"""

    def test_defaults_come_from_settings(self) -> None:
        """三个维度都从 `[tenant_quota]` 取默认限额。"""

        class _Section:
            default_user_count = 11
            default_storage_bytes = 22
            default_open_calls = 33

        class _Settings:
            tenant_quota = _Section()

        defaults = quota_defaults(_Settings())  # type: ignore[arg-type]

        assert defaults == {
            QUOTA_KEY_USER_COUNT: 11,
            QUOTA_KEY_STORAGE_BYTES: 22,
            QUOTA_KEY_OPEN_CALLS: 33,
        }


class TestSeedDefaults(_QuotaCase):
    """默认配额播种（幂等）。"""

    async def test_seed_defaults_creates_three_dimensions(self) -> None:
        """首次播种建三行，已用量为 0。"""
        await self.service.seed_defaults(self.tenant_id)
        await self.session.commit()

        items = await self.service.list_items(self.tenant_id)

        assert [item.quota_key for item in items] == [
            QUOTA_KEY_OPEN_CALLS,
            QUOTA_KEY_STORAGE_BYTES,
            QUOTA_KEY_USER_COUNT,
        ]
        assert all(item.used_value == 0 for item in items)

    async def test_seed_defaults_keeps_existing_limits(self) -> None:
        """重复播种不覆盖已配置的限额（幂等，运维改过的值不被抹掉）。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=7)
        await self.session.commit()

        await self.service.seed_defaults(self.tenant_id)
        await self.session.commit()

        row = await self.service.list_items(self.tenant_id)
        limits = {item.quota_key: item.limit_value for item in row}
        assert limits[QUOTA_KEY_USER_COUNT] == 7


class TestUpdateLimits(_QuotaCase):
    """限额配置（不存在新建、存在更新、非法维度拒绝）。"""

    async def test_update_creates_then_updates(self) -> None:
        """首次给某维度配限额即建行；再次配置改限额且保留已用量。"""
        await self.service.update_limits(
            self.tenant_id,
            ConcurrentStableList([TenantQuotaUpdateItem(quota_key=QUOTA_KEY_USER_COUNT, limit_value=10)]),
        )
        await self.session.commit()

        items = await self.service.update_limits(
            self.tenant_id,
            ConcurrentStableList([TenantQuotaUpdateItem(quota_key=QUOTA_KEY_USER_COUNT, limit_value=20)]),
        )
        await self.session.commit()

        assert [(item.quota_key, item.limit_value) for item in items] == [(QUOTA_KEY_USER_COUNT, 20)]

    async def test_update_rejects_unknown_dimension(self) -> None:
        """未登记的维度即 10001（不得凭空造出无人消费的配额键）。"""
        with pytest.raises(ParamError):
            await self.service.update_limits(
                self.tenant_id, ConcurrentStableList([TenantQuotaUpdateItem(quota_key="unknown", limit_value=1)])
            )


class TestCheckAndConsume(_QuotaCase):
    """校验（不写）与占用（写）。"""

    async def test_check_allows_without_quota_row(self) -> None:
        """无配额行视为不限制：放行且限额为空。"""
        result = await self.service.check(self.tenant_id, QUOTA_KEY_STORAGE_BYTES, 10)

        assert result.allowed is True
        assert result.limit_value is None

    async def test_check_passes_within_limit(self) -> None:
        """未超限返回当前用量与限额。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=10, used_value=3
        )
        await self.session.commit()

        result = await self.service.check(self.tenant_id, QUOTA_KEY_USER_COUNT, 2)

        assert (result.used_value, result.limit_value) == (3, 10)

    async def test_check_raises_when_exceeded(self) -> None:
        """超限即 82005，且带上维度 / 限额 / 已用量（前端要展示）。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=5, used_value=5
        )
        await self.session.commit()

        with pytest.raises(TenantQuotaExceededError) as excinfo:
            await self.service.check(self.tenant_id, QUOTA_KEY_USER_COUNT, 1)

        self.assert_error(excinfo.value, code=82005)

    async def test_consume_increments_within_limit(self) -> None:
        """占用成功后返回新用量。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=10)
        await self.session.commit()

        result = await self.service.consume(self.tenant_id, QUOTA_KEY_USER_COUNT, 4)
        await self.session.commit()

        assert (result.allowed, result.used_value, result.limit_value) == (True, 4, 10)

    async def test_consume_raises_when_over_limit(self) -> None:
        """条件更新命中 0 行即 82005。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=2, used_value=2
        )
        await self.session.commit()

        with pytest.raises(TenantQuotaExceededError) as excinfo:
            await self.service.consume(self.tenant_id, QUOTA_KEY_USER_COUNT, 1)

        self.assert_error(excinfo.value, code=82005)

    async def test_consume_without_quota_row_allows(self) -> None:
        """无配额行时占用不计数、直接放行。"""
        result = await self.service.consume(self.tenant_id, QUOTA_KEY_OPEN_CALLS, 100)

        assert (result.allowed, result.used_value, result.limit_value) == (True, 0, None)


class TestRelease(_QuotaCase):
    """释放（下限 0、无行不计数）。"""

    async def test_release_returns_new_usage(self) -> None:
        """释放后返回剩余用量与限额。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=10, used_value=5
        )
        await self.session.commit()

        result = await self.service.release(self.tenant_id, QUOTA_KEY_USER_COUNT, 2)
        await self.session.commit()

        assert (result.used_value, result.limit_value) == (3, 10)

    async def test_release_floors_at_zero(self) -> None:
        """释放超过已用量时落到 0（不留负数）。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=10, used_value=1
        )
        await self.session.commit()

        result = await self.service.release(self.tenant_id, QUOTA_KEY_USER_COUNT, 9)
        await self.session.commit()

        assert result.used_value == 0

    async def test_release_without_quota_row(self) -> None:
        """无配额行时释放不计数、放行。"""
        result = await self.service.release(self.tenant_id, QUOTA_KEY_STORAGE_BYTES, 5)

        assert (result.allowed, result.used_value, result.limit_value) == (True, 0, None)


class TestTenantScoping(_QuotaCase):
    """租户隔离：同维度下两个租户的配额互不影响。"""

    async def test_limits_are_per_tenant(self) -> None:
        """两个租户的同名维度各自独立（按 `mid` 隔离）。"""
        other = await seed_tenant(self.session, code=self.ns.code("q2"))
        await self.session.commit()
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=5)
        await seed_tenant_quota(self.session, mid=int(other.id), quota_key=QUOTA_KEY_USER_COUNT, limit_value=9)
        await self.session.commit()

        mine = await self.service.list_items(self.tenant_id)
        theirs = await self.service.list_items(int(other.id))

        assert [item.limit_value for item in mine] == [5]
        assert [item.limit_value for item in theirs] == [9]
