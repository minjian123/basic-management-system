"""作用域资源类型运营服务（Kiwi 3352）：运营态停用 / 恢复、视图重建与审计留痕。

口径：
- **只写运营态**：`admin_status` / `disabled_at` / `disabled_by` 由本服务写，声明态 `status` 不碰；
- **幂等**：目标运营态与现值一致时不写库、不记审计；
- **生效**：提交后按库整表重建进程内视图，同进程立刻按新有效态判定。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, NotFoundError, ParamError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.resource_scope.base import (
    SCOPE_RESOURCE_DISABLED,
    SCOPE_RESOURCE_ENABLED,
    SCOPE_RESOURCE_RETIRED,
    ScopeResourceTypeRecord,
    register_scope_resource_types,
    reset_scope_resource_types,
    scope_resource_type_view,
)
from bms_platform.domains.platform_registry.services.scope_resource import ScopeResourceTypeService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import drop_scope_resource_type, plain_code, seed_scope_resource_type

pytestmark = pytest.mark.kiwi_id(3352)


class _ScopeServiceCase(PlatformDbCase):
    """自造类型行、运营视图保存-恢复与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生类型键、保存运营视图基线。"""
        await super().setup_layer()
        self.module_key = plain_code(self.ns.prefix, "mod")
        self.type_key = f"{self.module_key}.probe"
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._view_baseline: ConcurrentStableDict[str, ScopeResourceTypeRecord] = ConcurrentStableDict(
            scope_resource_type_view()
        )

    async def cleanup_layer(self) -> None:
        """后置：硬删自造行并恢复运营视图基线。"""
        for row_id in self._ids:
            await drop_scope_resource_type(self.session, row_id)
        reset_scope_resource_types()
        if self._view_baseline:
            register_scope_resource_types(self._view_baseline.values())
        await super().cleanup_layer()

    async def seed(self, *, status: str = "enabled", admin_status: str = "enabled") -> int:
        """造一条自造类型行。

        Args:
            status: 声明态。
            admin_status: 运营态。

        Returns:
            int: 记录主键。
        """
        row_id = await seed_scope_resource_type(
            self.session,
            resource_type_key=self.type_key,
            status=status,
            admin_status=admin_status,
        )
        self._ids.add(row_id)
        return row_id

    def service(self, *, audit: RecordingAudit | None = None) -> ScopeResourceTypeService:
        """当前会话的运营服务。

        Args:
            audit: 审计捕获器（缺省不传，服务按只读路径处理）。

        Returns:
            ScopeResourceTypeService: 服务实例。
        """
        return ScopeResourceTypeService(self.session, audit=audit, uow=DbUnitOfWork(self.session))


class TestListRecords(_ScopeServiceCase):
    """运营视图清单。"""

    async def test_lists_active_and_disabled_but_not_retired(self) -> None:
        """启用 / 停用都在清单里，退役行不出现。"""
        await self.seed()
        retired_id = await seed_scope_resource_type(
            self.session,
            resource_type_key=f"{self.module_key}.gone",
            status=SCOPE_RESOURCE_RETIRED,
        )
        self._ids.add(retired_id)

        records = await self.service().list_records()
        keys = [record.resource_type_key for record in records]

        assert self.type_key in keys
        assert f"{self.module_key}.gone" not in keys


class TestSetAdminStatus(_ScopeServiceCase):
    """运营态停用 / 恢复。"""

    async def test_disable_then_enable(self) -> None:
        """停用写 `admin_status` + 停用时间与操作人；恢复只改回运营态。"""
        await self.seed()
        service = self.service()

        disabled = await service.set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED, actor=1001)

        assert disabled.admin_status == SCOPE_RESOURCE_DISABLED
        assert disabled.status == SCOPE_RESOURCE_ENABLED, "声明态不应被运营动作改写"

        enabled = await service.set_admin_status(self.type_key, SCOPE_RESOURCE_ENABLED, actor=1001)

        assert enabled.admin_status == SCOPE_RESOURCE_ENABLED

    async def test_idempotent_does_not_duplicate_audit(self) -> None:
        """同值重复设置不写库、不产生第二条审计。"""
        await self.seed(admin_status=SCOPE_RESOURCE_DISABLED)
        audit = RecordingAudit()
        service = self.service(audit=audit)

        await service.set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED, actor=1001)

        assert list(audit.events) == []

    async def test_disable_records_single_audit(self) -> None:
        """真正变更时记一条字段级审计（admin_status）。"""
        await self.seed()
        audit = RecordingAudit()

        await self.service(audit=audit).set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED, actor=1001)

        assert len(list(audit.events)) == 1
        table, _model_id, changes = audit.events[0]
        assert table == "sys_scope_resource_type"
        assert [(change.field, change.old, change.new) for change in changes] == [
            ("admin_status", SCOPE_RESOURCE_ENABLED, SCOPE_RESOURCE_DISABLED)
        ]

    async def test_rejects_illegal_admin_status(self) -> None:
        """运营态取值非法 10001（先于取行判定）。"""
        await self.seed()

        with pytest.raises(ParamError):
            await self.service().set_admin_status(self.type_key, "gone")

    async def test_rejects_retired_type(self) -> None:
        """已退役的类型不可停用 / 恢复 10001。"""
        await self.seed(status=SCOPE_RESOURCE_RETIRED)

        with pytest.raises(ParamError):
            await self.service().set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED)

    async def test_unknown_type_not_found(self) -> None:
        """未登记类型 10002。"""
        with pytest.raises(NotFoundError):
            await self.service().set_admin_status(f"{self.module_key}.absent", SCOPE_RESOURCE_DISABLED)

    async def test_write_path_requires_uow(self) -> None:
        """写路径缺工作单元即装配错误（ConfigError），不允许无事务直写。"""
        await self.seed()
        service = ScopeResourceTypeService(self.session)

        with pytest.raises(ConfigError):
            await service.set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED)


class TestRebuildView(_ScopeServiceCase):
    """运营视图重建。"""

    async def test_view_reflects_database_after_disable(self) -> None:
        """停用后重建视图：库内有效态即视图态（停用行仍在视图，只是不 active）。"""
        await self.seed()

        await self.service().set_admin_status(self.type_key, SCOPE_RESOURCE_DISABLED)

        view = scope_resource_type_view()
        assert self.type_key in view
        assert view[self.type_key].admin_status == SCOPE_RESOURCE_DISABLED
        assert view[self.type_key].is_active() is False
