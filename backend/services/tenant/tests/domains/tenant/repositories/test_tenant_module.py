"""租户模块仓储（Kiwi 3400）：`sys_tenant_module` 的清单读、开通 upsert 与状态切换。

「开通」是幂等 upsert（不存在建行、已停用复活、已启用不动），「开关」只切状态并记两侧时间戳；
两者写错会让模块门禁长期放行或长期拦截，故逐态验证。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.tenant.tenant_module import TENANT_MODULE_DISABLED, TENANT_MODULE_ENABLED
from bms_tenant.domains.tenant.repositories.tenant_module import TenantModuleRepository
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_tenant, seed_tenant_module

pytestmark = pytest.mark.kiwi_id(3400)

_PUR = "pur"
_PAY = "pay"


class _ModuleCase(TenantDbCase):
    """模块仓储用例共用：仓储实例与一个本用例的租户主键。"""

    repo: TenantModuleRepository
    tenant_id: int

    async def setup_layer(self) -> None:
        """开会话后造一条本用例租户并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = TenantModuleRepository(self.session)
        row = await seed_tenant(self.session, code=self.ns.code("m"))
        await self.session.commit()
        self.tenant_id = int(row.id)


class TestReads(_ModuleCase):
    """清单 / 单行 / 状态映射。"""

    async def test_list_contains_disabled_rows_sorted(self) -> None:
        """清单含已停用行（存量可查），按模块标识升序。"""
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_DISABLED)
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PAY, status=TENANT_MODULE_ENABLED)
        await self.session.commit()

        rows = await self.repo.list_by_tenant(self.tenant_id)

        assert [(row.module_key, row.status) for row in rows] == [
            (_PAY, TENANT_MODULE_ENABLED),
            (_PUR, TENANT_MODULE_DISABLED),
        ]

    async def test_get_absent_returns_none(self) -> None:
        """未开通的模块返回 None。"""
        assert await self.repo.get(self.tenant_id, _PUR) is None

    async def test_status_map_projects_keys(self) -> None:
        """状态映射按模块标识投影状态值。"""
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_ENABLED)
        await self.session.commit()

        status_map = await self.repo.status_map(self.tenant_id)

        assert status_map.get(_PUR) == TENANT_MODULE_ENABLED


class TestOpen(_ModuleCase):
    """开通 upsert（幂等）。"""

    async def test_open_creates_rows_with_operator(self) -> None:
        """不存在则建启用行并记开通人与时刻。"""
        rows = await self.repo.open(
            tenant_id=self.tenant_id, module_keys=ConcurrentStableList([_PUR, _PAY]), opened_by=1001
        )
        await self.session.commit()

        assert [row.module_key for row in rows] == [_PUR, _PAY]
        assert all(row.status == TENANT_MODULE_ENABLED for row in rows)
        assert all(int(row.opened_by or 0) == 1001 for row in rows)
        assert all(row.opened_at is not None for row in rows)

    async def test_open_revives_disabled_row(self) -> None:
        """已停用行重新开通：状态回启用、清空停用时刻。"""
        row = await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_DISABLED, closed_at=None
        )
        await self.session.commit()

        await self.repo.open(tenant_id=self.tenant_id, module_keys=ConcurrentStableList([_PUR]))
        await self.session.commit()

        refreshed = await self.repo.get(self.tenant_id, _PUR)
        assert refreshed is not None
        assert int(refreshed.id) == int(row.id)
        assert refreshed.status == TENANT_MODULE_ENABLED
        assert refreshed.closed_at is None

    async def test_open_is_idempotent_for_enabled_row(self) -> None:
        """已启用行重复开通不改行数与状态（幂等）。"""
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_ENABLED)
        await self.session.commit()

        await self.repo.open(tenant_id=self.tenant_id, module_keys=ConcurrentStableList([_PUR, _PUR]))
        await self.session.commit()

        rows = await self.repo.list_by_tenant(self.tenant_id)
        assert [row.module_key for row in rows] == [_PUR]


class TestSetStatus(_ModuleCase):
    """状态切换（停用记 `closed_at`、启用记 `opened_at`）。"""

    async def test_disable_records_closed_at(self) -> None:
        """停用写停用时刻、状态置 disabled。"""
        row = await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_ENABLED)
        await self.session.commit()

        await self.repo.set_status(row, TENANT_MODULE_DISABLED)
        await self.session.commit()

        assert row.status == TENANT_MODULE_DISABLED
        assert row.closed_at is not None

    async def test_reenable_clears_closed_at_and_records_operator(self) -> None:
        """重新启用清空停用时刻并记操作人。"""
        row = await seed_tenant_module(self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_DISABLED)
        await self.session.commit()

        await self.repo.set_status(row, TENANT_MODULE_ENABLED, opened_by=2002)
        await self.session.commit()

        assert row.status == TENANT_MODULE_ENABLED
        assert row.closed_at is None
        assert row.opened_at is not None
        assert int(row.opened_by or 0) == 2002

    async def test_reenable_without_operator_keeps_previous(self) -> None:
        """不给操作人时保留原开通人（运维重放不抹掉审计痕迹）。"""
        row = await seed_tenant_module(
            self.session, mid=self.tenant_id, module_key=_PUR, status=TENANT_MODULE_DISABLED, opened_by=1001
        )
        await self.session.commit()

        await self.repo.set_status(row, TENANT_MODULE_ENABLED)
        await self.session.commit()

        assert int(row.opened_by or 0) == 1001
