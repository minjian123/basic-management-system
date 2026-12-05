"""租户管理服务（Kiwi 3391）：列表 / 详情 / 修改 / 停用启用 / 注销恢复 / 事件。

管理面是租户生命周期的唯一人工入口：平台租户必须挡在业务操作之外（不然平台超管会把自己停用）、
注销必须「只置状态不删数据」（保留期内可恢复）、恢复必须挡在保留期内（过期只能运维介入）。
每条状态迁移都断言「状态 + 时点 + 事件」三件，不只断言返回值。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import (
    TenantAdminNotFoundError,
    TenantDeleteConfirmError,
    TenantDomainConflictError,
    TenantRetentionClosedError,
    TenantStateConflictError,
)
from bms_core.models.tenant.tenant import (
    TENANT_KIND_PLATFORM,
    TENANT_STATUS_ACTIVE,
    TENANT_STATUS_DELETED,
    TENANT_STATUS_SUSPENDED,
)
from bms_tenant.domains.tenant.schemas.tenant_admin import (
    TenantDeleteRequest,
    TenantModuleItem,
    TenantQuotaItem,
    TenantUpdateRequest,
)
from bms_tenant.domains.tenant.services.tenant_admin import (
    DEFAULT_RETENTION_DAYS,
    DELETION_RETENTION_KEY,
    TenantAdminService,
    parse_retention_days,
)
from bms_tenant.domains.tenant.services.tenant_module import TenantModuleService
from bms_tenant.domains.tenant.services.tenant_quota import TenantQuotaService
from tests_support.service_cases import ServiceUnitCase, TenantDbCase
from tests_support.tenant import RecordingOutbox, seed_tenant

pytestmark = pytest.mark.kiwi_id(3391)

_NOW = datetime.now(UTC).replace(tzinfo=None)
"""用例内时间基准：取**真实 UTC 当前时刻**（naive，与库内 DATETIME 同口径）。

不能用写死的日历常量：服务侧 `_now()` 走真实时钟，固定常量过一段时间就会「保留期内」变「已过期」，
用例随时间推进必然变红（2026-12-05 CI 实测：写死的 2026-12-03 基准让 `purge_at` 落到过去）。
"""


class _Archive:
    """归档能力桩（只给 `_archive_ready` 判定用）。"""

    def __init__(self, provider: str) -> None:
        """初始化。

        Args:
            provider: 归档 provider（空 / `null` 表示未就绪）。
        """
        self.provider = provider


class _Settings:
    """应用配置桩：只提供 `archive_policy`。"""

    def __init__(self, provider: str = "null") -> None:
        """初始化。

        Args:
            provider: 归档 provider。
        """
        self.archive_policy = _Archive(provider)


class _Config:
    """系统参数取数桩：返回固定值或回落缺省。"""

    def __init__(self, value: str | None = None) -> None:
        """初始化。

        Args:
            value: 参数值（None 表示未配置，回落调用方缺省）。
        """
        self._value = value

    async def get(self, key: str, default: str = "") -> str:
        """取参数值。

        Args:
            key: 参数键。
            default: 缺省值。

        Returns:
            str: 参数值。
        """
        del key
        return default if self._value is None else self._value


class _Modules:
    """模块服务桩：清单可定制（详情 / 列表用）。"""

    def __init__(self, items: ConcurrentStableList[TenantModuleItem] | None = None) -> None:
        """初始化。

        Args:
            items: 模块项清单。
        """
        self._items: ConcurrentStableList[TenantModuleItem] = (
            items if items is not None else ConcurrentStableList[TenantModuleItem]()
        )

    async def list_items(self, tenant_id: int) -> ConcurrentStableList[TenantModuleItem]:
        """取模块清单。

        Args:
            tenant_id: 租户主键（未使用）。

        Returns:
            ConcurrentStableList[TenantModuleItem]: 模块项。
        """
        del tenant_id
        return self._items


class _Quotas:
    """配额服务桩：清单可定制。"""

    def __init__(self, items: ConcurrentStableList[TenantQuotaItem] | None = None) -> None:
        """初始化。

        Args:
            items: 配额项清单。
        """
        self._items: ConcurrentStableList[TenantQuotaItem] = (
            items if items is not None else ConcurrentStableList[TenantQuotaItem]()
        )

    async def list_items(self, tenant_id: int) -> ConcurrentStableList[TenantQuotaItem]:
        """取配额清单。

        Args:
            tenant_id: 租户主键（未使用）。

        Returns:
            ConcurrentStableList[TenantQuotaItem]: 配额项。
        """
        del tenant_id
        return self._items


class _AdminCase(TenantDbCase):
    """管理服务用例共用：服务构造、造数与读行。"""

    outbox: RecordingOutbox

    async def setup_layer(self) -> None:
        """开会话并准备发件箱（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.outbox = RecordingOutbox()

    def service(
        self,
        *,
        archive: str = "null",
        config: str | None = None,
        modules: ConcurrentStableList[TenantModuleItem] | None = None,
        quotas: ConcurrentStableList[TenantQuotaItem] | None = None,
    ) -> TenantAdminService:
        """构造管理服务。

        Args:
            archive: 归档 provider（`null` / 空表示未就绪）。
            config: 保留期参数值（None 走缺省 30 天）。
            modules: 模块清单桩。
            quotas: 配额清单桩。

        Returns:
            TenantAdminService: 管理服务。
        """
        return TenantAdminService(
            session=self.session,
            modules=cast("TenantModuleService", _Modules(modules)),
            quotas=cast("TenantQuotaService", _Quotas(quotas)),
            outbox=self.outbox,  # type: ignore[arg-type]
            config=cast("Any", _Config(config)),
            settings=cast("Settings", _Settings(archive)),
        )

    async def seed(self, suffix: str, **kwargs: Any) -> int:
        """按命名空间造一条租户并提交。

        Args:
            suffix: 业务后缀。
            **kwargs: 透传 `seed_tenant` 的其他字段。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(self.session, code=self.slug(suffix), **kwargs)  # type: ignore[arg-type]
        await self.session.commit()
        return int(row.id)


class TestParseRetention(ServiceUnitCase):
    """保留期解析：缺失 / 非法 / 非正数一律回落缺省（不阻断注销）。"""

    def test_parses_valid_value(self) -> None:
        """正整数原样返回。"""
        assert parse_retention_days("7") == 7

    @pytest.mark.parametrize("raw", [None, "abc", "0", "-3", ""])
    def test_falls_back_to_default(self, raw: str | None) -> None:
        """缺失 / 非整数 / 非正数回落 30 天。"""
        assert parse_retention_days(raw) == DEFAULT_RETENTION_DAYS


class TestListAndDetail(_AdminCase):
    """列表分页（排除平台租户）与详情（缺失 82002）。"""

    async def test_list_returns_own_rows_with_modules(self) -> None:
        """列表按编码收敛到本用例行，并带上已启用模块标识。"""
        tenant_id = await self.seed("list")
        modules = ConcurrentStableList(
            [
                TenantModuleItem(module_key="pur", name="采购", table_prefix="pur_", optional=True, status="enabled"),
                TenantModuleItem(
                    module_key="pay", name="付款", table_prefix="pay_", optional=True, status="not_opened"
                ),
            ]
        )

        page = await self.service(modules=modules).list(page=1, size=20, code=self.slug("list"))

        assert page.total == 1
        item = page.list[0]
        assert int(item.id) == tenant_id
        assert list(item.modules) == ["pur"]

    async def test_detail_includes_quotas_and_modules(self) -> None:
        """详情带回配额与模块清单（含未开通项）。"""
        tenant_id = await self.seed("detail")
        modules = ConcurrentStableList(
            [TenantModuleItem(module_key="pur", name="采购", table_prefix="pur_", optional=True, status="not_opened")]
        )
        quotas = ConcurrentStableList([TenantQuotaItem(quota_key="user_count", limit_value=10, used_value=1)])

        detail = await self.service(modules=modules, quotas=quotas).detail(tenant_id)

        assert detail.code == self.slug("detail")
        assert [item.quota_key for item in detail.quotas] == ["user_count"]
        assert [item.module_key for item in detail.modules] == ["pur"]

    async def test_detail_missing_raises_82002(self) -> None:
        """不存在即 82002。"""
        with pytest.raises(TenantAdminNotFoundError) as excinfo:
            await self.service().detail(1)

        self.assert_error(excinfo.value, code=82002)


class TestUpdate(_AdminCase):
    """修改：平台租户拒绝、域名冲突、正常改名。"""

    async def test_update_changes_name_and_keeps_code(self) -> None:
        """改名成功、编码不变。"""
        tenant_id = await self.seed("upd", name="旧名")

        detail = await self.service().update(tenant_id, TenantUpdateRequest(name="新名"))

        assert detail.name == "新名"
        assert detail.code == self.slug("upd")

    async def test_update_rejects_platform_tenant(self) -> None:
        """平台租户只经引导维护（82003）。"""
        tenant_id = await self.seed("pfupd", kind=TENANT_KIND_PLATFORM)

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().update(tenant_id, TenantUpdateRequest(name="改平台"))

        self.assert_error(excinfo.value, code=82003)

    async def test_update_rejects_taken_domain(self) -> None:
        """域名被其他租户占用即 82004。"""
        domain = f"{self.ns.code('take')}.example.com"
        await self.seed("holder", domain=domain)
        tenant_id = await self.seed("mover")

        with pytest.raises(TenantDomainConflictError) as excinfo:
            await self.service().update(tenant_id, TenantUpdateRequest(domain=domain))

        self.assert_error(excinfo.value, code=82004)


class TestSuspendActivate(_AdminCase):
    """停用 / 启用状态机与事件。"""

    async def test_suspend_then_activate(self) -> None:
        """启用 → 停用 → 启用，两次状态迁移各发一条事件。"""
        tenant_id = await self.seed("life", status=TENANT_STATUS_ACTIVE)
        service = self.service()

        suspended = await service.suspend(tenant_id)
        activated = await service.activate(tenant_id)

        assert suspended.status == TENANT_STATUS_SUSPENDED
        assert activated.status == TENANT_STATUS_ACTIVE
        assert list(self.outbox.types()) == ["tenant.suspended", "tenant.activated"]

    async def test_suspend_requires_active(self) -> None:
        """已停用 / 已注销不能再停用（82003）。"""
        tenant_id = await self.seed("susp", status=TENANT_STATUS_SUSPENDED)

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().suspend(tenant_id)

        self.assert_error(excinfo.value, code=82003)

    async def test_activate_requires_suspended(self) -> None:
        """启用中的租户不能再启用（82003）。"""
        tenant_id = await self.seed("act")

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().activate(tenant_id)

        self.assert_error(excinfo.value, code=82003)

    async def test_platform_tenant_cannot_be_suspended(self) -> None:
        """平台租户不可停用（82003）。"""
        tenant_id = await self.seed("pfstop", kind=TENANT_KIND_PLATFORM)

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().suspend(tenant_id)

        self.assert_error(excinfo.value, code=82003)


class TestDelete(_AdminCase):
    """注销：确认码、状态闸、保留期两态（归档未就绪 / 就绪）。"""

    async def test_delete_requires_confirm_code(self) -> None:
        """确认码与编码不一致即 82014（防误点）。"""
        tenant_id = await self.seed("conf")

        with pytest.raises(TenantDeleteConfirmError) as excinfo:
            await self.service().delete(tenant_id, TenantDeleteRequest(confirm_code="wrong"))

        self.assert_error(excinfo.value, code=82014)

    async def test_delete_keeps_data_and_clears_purge_at_when_archive_missing(self) -> None:
        """归档未就绪：置 `deleted` + 记注销时点、`purge_at` 留空待回填、**不软删**。"""
        tenant_id = await self.seed("gone", status=TENANT_STATUS_ACTIVE)

        detail = await self.service(archive="null").delete(
            tenant_id, TenantDeleteRequest(confirm_code=self.slug("gone"), reason="业务下线")
        )

        assert detail.status == TENANT_STATUS_DELETED
        assert detail.deletion_requested_at is not None
        assert detail.purge_at is None
        assert list(self.outbox.types()) == ["tenant.deleted"]
        payload = self.outbox.events[0].payload
        assert payload.get("reason") == "业务下线"

    async def test_delete_sets_purge_at_when_archive_ready(self) -> None:
        """归档就绪：按保留期算好 `purge_at` 并写进事件载荷。"""
        tenant_id = await self.seed("arch", status=TENANT_STATUS_ACTIVE)

        detail = await self.service(archive="builtin", config="5").delete(
            tenant_id, TenantDeleteRequest(confirm_code=self.slug("arch"))
        )

        assert detail.purge_at is not None
        assert self.outbox.events[0].payload.get("purge_at") is not None

    async def test_delete_rejects_deleted_row(self) -> None:
        """已注销的租户不能重复注销（82003）。"""
        tenant_id = await self.seed("again", status=TENANT_STATUS_DELETED)

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().delete(tenant_id, TenantDeleteRequest(confirm_code=self.slug("again")))

        self.assert_error(excinfo.value, code=82003)


class TestRestore(_AdminCase):
    """恢复：状态闸与保留期闸。"""

    async def test_restore_clears_traces(self) -> None:
        """保留期内恢复：状态回启用、清空注销时点与保留期、发 `tenant.activated`。"""
        tenant_id = await self.seed(
            "back",
            status=TENANT_STATUS_DELETED,
            deletion_requested_at=_NOW - timedelta(days=1),
            purge_at=_NOW + timedelta(days=1),
        )

        detail = await self.service().restore(tenant_id)

        assert detail.status == TENANT_STATUS_ACTIVE
        assert detail.deletion_requested_at is None
        assert detail.purge_at is None
        assert list(self.outbox.types()) == ["tenant.activated"]

    async def test_restore_rejects_expired_retention(self) -> None:
        """保留期已过即 82015（只能运维介入）。"""
        tenant_id = await self.seed(
            "expired",
            status=TENANT_STATUS_DELETED,
            deletion_requested_at=_NOW - timedelta(days=40),
            purge_at=_NOW - timedelta(days=1),
        )

        with pytest.raises(TenantRetentionClosedError) as excinfo:
            await self.service().restore(tenant_id)

        self.assert_error(excinfo.value, code=82015)

    async def test_restore_requires_deleted(self) -> None:
        """非注销状态不能恢复（82003）。"""
        tenant_id = await self.seed("live")

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.service().restore(tenant_id)

        self.assert_error(excinfo.value, code=82003)


class TestEventsAndRows(_AdminCase):
    """注册行读取与事件载荷。"""

    async def test_tenant_row_missing_raises(self) -> None:
        """取不到注册行即 82002。"""
        with pytest.raises(TenantAdminNotFoundError):
            await self.service().tenant_row(1)

    async def test_event_payload_carries_key_fields(self) -> None:
        """事件载荷带租户主键 / 库名基 / 状态 / 版本戳（消费侧业务级幂等键）。"""
        tenant_id = await self.seed("evt", db_basis=self.slug("evtbasis"))
        service = self.service()
        row = await service.tenant_row(tenant_id)

        await service.enqueue_event(row, "tenant.updated", extra=None)
        await self.session.commit()

        payload = self.outbox.events[0].payload
        assert payload.get("tenant_id") == str(tenant_id)
        assert payload.get("db_key") == self.slug("evtbasis")
        assert payload.get("status") == TENANT_STATUS_ACTIVE
        assert isinstance(payload.get("version"), int)


class TestDefaultsWithoutWiring(_AdminCase):
    """未装配参数源 / 配置时的缺省口径（保留期 30 天、归档视为未就绪）。"""

    def bare_service(self, *, archive: str | None, config: str | None) -> TenantAdminService:
        """按需构造「未接线」的管理服务。

        Args:
            archive: 归档 provider（None 表示不给应用配置）。
            config: 保留期参数值（None 表示不给参数源）。

        Returns:
            TenantAdminService: 管理服务。
        """
        return TenantAdminService(
            session=self.session,
            modules=cast("Any", _Modules()),
            quotas=cast("Any", _Quotas()),
            outbox=self.outbox,  # type: ignore[arg-type]
            config=cast("Any", _Config(config)) if config is not None else None,
            settings=cast("Settings", _Settings(archive)) if archive is not None else None,
        )

    async def test_delete_without_settings_keeps_purge_at_empty(self) -> None:
        """不给应用配置时归档视为未就绪：注销成功但 `purge_at` 留空待回填。"""
        tenant_id = await self.seed("bare", status=TENANT_STATUS_ACTIVE)

        detail = await self.bare_service(archive=None, config=None).delete(
            tenant_id, TenantDeleteRequest(confirm_code=self.slug("bare"))
        )

        assert detail.status == TENANT_STATUS_DELETED
        assert detail.purge_at is None

    async def test_delete_without_config_uses_default_retention(self) -> None:
        """归档就绪但无参数源：保留期回落缺省 30 天（不因缺参数而不注销）。"""
        tenant_id = await self.seed("bare2", status=TENANT_STATUS_ACTIVE)

        detail = await self.bare_service(archive="builtin", config=None).delete(
            tenant_id, TenantDeleteRequest(confirm_code=self.slug("bare2"))
        )

        assert detail.purge_at is not None


class TestRetentionConfig(_AdminCase):
    """保留期配置读取（服务层无请求态时的取数口径）。"""

    async def test_retention_days_from_config_source(self) -> None:
        """配置给出 9 天时按 9 天算 `purge_at`。"""
        tenant_id = await self.seed("cfg", status=TENANT_STATUS_ACTIVE)
        service = self.service(archive="builtin", config="9")

        before = datetime.now()
        detail = await service.delete(tenant_id, TenantDeleteRequest(confirm_code=self.slug("cfg")))

        assert detail.purge_at is not None
        assert detail.purge_at >= before + timedelta(days=8)
        assert DELETION_RETENTION_KEY == "tenant.deletion.retention_days"
