"""租户清理服务（Kiwi 3393）：保留期回填、到期扫描与逐库删除。

清理是**不可逆**动作：状态不对就删会把停用租户的库删掉；存档未就绪就回填会让清理在数据还没归档
前启动；删库部分失败却删注册行则永久丢掉重试依据。三类边界都必须以真库行验证（删库本身用注入的
执行器替身——真实删库归运维通道，用例无权真删他服务的租户库）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import get_tenant_context
from bms_core.core.exceptions import ConfigError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext, TenantNotFoundError
from bms_core.models.tenant.tenant import (
    TENANT_KIND_PLATFORM,
    TENANT_STATUS_ACTIVE,
    TENANT_STATUS_DELETED,
    TENANT_STATUS_SUSPENDED,
)
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from bms_tenant.domains.tenant.services.platform_config import (
    PlatformTenantConfigSource,
    platform_tenant_context,
    repository_tenant_context_provider,
    tenant_source_context_provider,
)
from bms_tenant.domains.tenant.services.tenant_purge import (
    PURGED_EVENT,
    TenantPurgeService,
)
from tests_support.service_cases import TenantSessionCase
from tests_support.tenant import RecordingOutbox, seed_tenant

pytestmark = pytest.mark.kiwi_id(3393)

_NOW = datetime(2026, 12, 3, 12, 0, 0)


class _Archive:
    """归档能力桩：只提供 `_archive_ready` 判定所需的一个字段。"""

    def __init__(self, provider: str) -> None:
        """初始化。

        Args:
            provider: 归档执行器 provider（空 / `null` 表示未就绪）。
        """
        self.provider = provider


class _Settings:
    """应用配置桩：只提供清理编排读取的 `archive_policy`。"""

    def __init__(self, provider: str) -> None:
        """初始化。

        Args:
            provider: 归档执行器 provider。
        """
        self.archive_policy = _Archive(provider)


class _Config:
    """系统参数取数桩：返回固定值或回落缺省（与 `TenantAdminService` 用例同形）。

    为什么必须有它：保留期是**平台默认参数**（初始化通道已播种 `is_overridden=false` 行），
    用例若自己往 `sys_config` 插一行同键，唯一约束含 `deleted_at`（PG 下 NULL 不去重）会留下
    两行，而取数是 `limit(1)` 无排序——结果不确定且污染同轮其他用例。改走注入端口后，
    用例不写共享库任何平台默认行。
    """

    def __init__(self, value: str | None = None) -> None:
        """初始化。

        Args:
            value: 参数值（None 表示未配置，回落调用方缺省）。
        """
        self._value = value

    async def get(self, key: str, default: str = "") -> str:
        """取参数值。

        Args:
            key: 参数键（未使用）。
            default: 缺省值。

        Returns:
            str: 参数值。
        """
        del key
        return default if self._value is None else self._value


class _DropRecorder:
    """删库执行器替身：记录每次调用，可按服务名制造失败。"""

    def __init__(self, *, failing_service: str | None = None) -> None:
        """初始化。

        Args:
            failing_service: 需要抛错的服务标识（None 表示全部成功）。
        """
        self._failing_service = failing_service
        self.calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    async def __call__(self, service: str, db_basis: str) -> bool:
        """记录并（按需）抛错。

        Args:
            service: 服务标识。
            db_basis: 租户库名基。

        Returns:
            bool: 恒 True。

        Raises:
            RuntimeError: 该服务在失败清单内。
        """
        if service == self._failing_service:
            raise RuntimeError(f"drop failed: {service}")
        self.calls.add((service, db_basis))
        return True


class _PurgeCase(TenantSessionCase):
    """清理服务用例共用：构造服务与造注销租户（带装配态配置，运维通道解析要用）。"""

    outbox: RecordingOutbox

    async def setup_layer(self) -> None:
        """开会话并准备记录型发件箱（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.outbox = RecordingOutbox()

    def service(
        self,
        *,
        archive: str = "builtin",
        services: ConcurrentStableFrozenList[str] | None = None,
        drop: _DropRecorder | None = None,
        settings: bool = True,
        clock: bool = True,
        config: str | None = None,
    ) -> TenantPurgeService:
        """构造清理服务。

        Args:
            archive: 归档 provider（空串 / `null` 表示未就绪）。
            services: 服务清单（None 取 `platform` + `file` 两件）。
            drop: 删库执行器替身（None 走运维通道解析）。
            settings: 是否给应用配置（False 用于验证「既无执行器也无配置」的配置错误）。
            clock: 是否注入固定时钟（False 走真实时钟）。
            config: 保留期参数值（None 走会话直读平台库，即缺省 30 天）。

        Returns:
            TenantPurgeService: 清理服务。
        """
        chosen = services if services is not None else ConcurrentStableFrozenList(("platform", "file"))
        return TenantPurgeService(
            session=self.session,
            outbox=self.outbox,  # type: ignore[arg-type]
            settings=_Settings(archive) if settings else None,  # type: ignore[arg-type]
            services=lambda: ConcurrentStableList(chosen),
            drop=drop,
            clock=(lambda: _NOW) if clock else None,
            config=cast("Any", _Config(config)) if config is not None else None,
        )

    async def seed_deleted(self, suffix: str, **kwargs: object) -> int:
        """造一条已注销租户并提交。

        Args:
            suffix: 业务后缀。
            **kwargs: 透传 `seed_tenant` 的其他字段。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(
            self.session,
            code=self.ns.code(suffix),
            status=TENANT_STATUS_DELETED,
            **kwargs,  # type: ignore[arg-type]
        )
        await self.session.commit()
        return int(row.id)

    async def row_exists(self, tenant_id: int) -> bool:
        """判断注册行是否还在。

        Args:
            tenant_id: 租户主键。

        Returns:
            bool: 存在为 True。
        """
        return await TenantRegistryRepository(self.session).by_id(tenant_id) is not None


class TestScan(_PurgeCase):
    """扫描：归档未就绪不回填，就绪则回填并给出到期目标。"""

    async def test_archive_not_ready_keeps_purge_at_empty(self) -> None:
        """归档未就绪时不回填（清理继续等待，不提前删库）。"""
        tenant_id = await self.seed_deleted("wait", deletion_requested_at=_NOW)

        outcome = await self.service(archive="").scan(only_codes=ConcurrentStableList([self.ns.code("wait")]))

        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        assert row.purge_at is None
        assert outcome.backfilled == 0
        assert list(outcome.targets) == []

    async def test_archive_ready_backfills_retention(self) -> None:
        """归档就绪时按保留期回填（缺省 30 天，从当下起算）。"""
        tenant_id = await self.seed_deleted("fill", deletion_requested_at=_NOW)

        outcome = await self.service(config="30").scan(only_codes=ConcurrentStableList([self.ns.code("fill")]))

        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        assert row.purge_at is not None
        assert outcome.backfilled == 1
        assert list(outcome.targets) == []

    async def test_scan_reports_due_targets(self) -> None:
        """已到期租户进目标清单，带主键 / 编码 / 版本戳（幂等键第三段）。"""
        tenant_id = await self.seed_deleted("due", purge_at=_NOW - timedelta(hours=1))

        outcome = await self.service(config="30").scan(only_codes=ConcurrentStableList([self.ns.code("due")]))

        assert [(item.tenant_id, item.code) for item in outcome.targets] == [(tenant_id, self.ns.code("due"))]
        assert outcome.targets[0].version >= 1

    async def test_retention_days_from_config(self) -> None:
        """保留期取系统参数端口（注入值即时生效，不写共享库平台默认行）。"""
        tenant_id = await self.seed_deleted("cfg", deletion_requested_at=_NOW)

        await self.service(config="1").scan(only_codes=ConcurrentStableList([self.ns.code("cfg")]))

        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        assert row.purge_at is not None
        assert row.purge_at.date() == (_NOW + timedelta(days=1)).date()

    async def test_retention_days_defaults_when_config_not_injected(self) -> None:
        """未注入参数端口时回落代码缺省 30 天（不再跨数据源直读平台库）。"""
        tenant_id = await self.seed_deleted("nocfg", deletion_requested_at=_NOW)

        outcome = await self.service(config=None).scan(only_codes=ConcurrentStableList([self.ns.code("nocfg")]))

        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        assert row.purge_at is not None
        assert row.purge_at.date() == (_NOW + timedelta(days=30)).date()
        assert outcome.backfilled == 1


class _RecordingConfig(BaseConfigSource):
    """记录取数时上下文的配置源桩。"""

    plugin_name = "recording"

    def __init__(self, *, raises: bool = False) -> None:
        """初始化。

        Args:
            raises: 取数时是否抛错（验证异常也恢复上下文）。
        """
        self._raises = raises
        self.contexts: ConcurrentStableList[TenantContext | None] = ConcurrentStableList()

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """记录当前上下文并返回固定键值。"""
        del keys
        self.contexts.add(get_tenant_context())
        if self._raises:
            raise RuntimeError("config failed")
        return ConcurrentStableDict({"tenant.deletion.retention_days": "7"})


class _Lookup:
    """租户源桩：按编码返回固定上下文并记录调用。"""

    def __init__(self, context: TenantContext) -> None:
        """初始化。"""
        self._context = context
        self.codes: ConcurrentStableList[str] = ConcurrentStableList()

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按编码返回上下文。"""
        del readonly
        self.codes.add(code)
        if code != self._context.code:
            raise TenantNotFoundError(code)
        return self._context


class TestPlatformTenantConfigSource(_PurgeCase):
    """平台租户配置源包装：固定平台租户上下文并恢复。"""

    async def test_wraps_repository_context_and_restores(self) -> None:
        """仓储解析平台租户行后取数，上下文含平台主键并恢复到调用前。"""
        code = self.ns.code("plat")
        row = await seed_tenant(
            self.session,
            code=code,
            name="",
            domain=self.ns.code("dom"),
            kind=TENANT_KIND_PLATFORM,
            db_basis=self.ns.code("basis"),
        )
        await self.session.commit()
        inner = _RecordingConfig()
        provider = repository_tenant_context_provider(TenantRegistryRepository(self.session), code)
        source = PlatformTenantConfigSource(inner, provider)

        result = await source.get_many(ConcurrentStableList(["tenant.deletion.retention_days"]))

        assert result.get("tenant.deletion.retention_days") == "7"
        seen = inner.contexts[0]
        assert seen is not None
        assert (seen.code, seen.tenant_id, seen.name, seen.db_key) == (
            code,
            int(row.id),
            code,
            build_tenant_db_key(self.ns.code("basis")),
        )
        assert get_tenant_context() is None

    async def test_missing_platform_row_falls_back_to_code_context(self) -> None:
        """平台租户行缺失时回落仅编码上下文，不抛错阻断取数。"""
        code = self.ns.code("absentplat")
        inner = _RecordingConfig()
        source = PlatformTenantConfigSource(
            inner,
            repository_tenant_context_provider(TenantRegistryRepository(self.session), code),
        )

        result = await source.get_many(ConcurrentStableList(["tenant.deletion.retention_days"]))

        assert result.get("tenant.deletion.retention_days") == "7"
        seen = inner.contexts[0]
        assert seen is not None
        assert (seen.code, seen.tenant_id, seen.db_key) == (code, None, build_tenant_db_key(code))
        assert get_tenant_context() is None

    async def test_platform_row_without_database_basis_falls_back_to_code(self) -> None:
        """平台租户行缺库名对照时以编码作库键基，名称缺失回落编码。"""
        code = self.ns.code("nobasis")
        row = await seed_tenant(self.session, code=code, name="", kind=TENANT_KIND_PLATFORM)
        await self.session.commit()

        context = await platform_tenant_context(TenantRegistryRepository(self.session), code)

        assert (context.code, context.tenant_id, context.name, context.db_key) == (
            code,
            int(row.id),
            code,
            build_tenant_db_key(code),
        )

    async def test_restores_context_on_error(self) -> None:
        """内层取数异常时也恢复原上下文。"""
        context = TenantContext(code="platform", db_key="tenant_platform", name="平台", tenant_id=1)

        async def _provider() -> TenantContext:
            return context

        source = PlatformTenantConfigSource(_RecordingConfig(raises=True), _provider)

        with pytest.raises(RuntimeError):
            await source.get_many(ConcurrentStableList(["k"]))

        assert get_tenant_context() is None

    async def test_tenant_source_provider_delegates_by_code(self) -> None:
        """请求态租户源提供者按平台编码解析上下文。"""
        context = TenantContext(code="platform", db_key="tenant_platform", name="平台", tenant_id=1)
        lookup = _Lookup(context)
        provider = tenant_source_context_provider(cast("Any", lookup), "platform")

        resolved = await provider()

        assert resolved is context
        assert list(lookup.codes) == ["platform"]


class TestPurgeSkips(_PurgeCase):
    """不改状态机的四种跳过（幂等、零副作用）。"""

    async def test_missing_row(self) -> None:
        """注册行不存在：跳过并标 `missing`（作业重放不会再删）。"""
        outcome = await self.service(drop=_DropRecorder()).purge(1)

        assert (outcome.status, outcome.reason) == ("skipped", "missing")

    async def test_status_not_deleted(self) -> None:
        """未注销的租户不得清理（停用 ≠ 注销）。"""
        row = await seed_tenant(self.session, code=self.ns.code("live"), status=TENANT_STATUS_SUSPENDED)
        await self.session.commit()

        outcome = await self.service(drop=_DropRecorder()).purge(int(row.id))

        assert outcome.status == "skipped"
        assert outcome.reason == f"status={TENANT_STATUS_SUSPENDED}"

    async def test_purge_at_empty(self) -> None:
        """保留期未回填（归档未就绪）时跳过，不删库。"""
        tenant_id = await self.seed_deleted("noat", deletion_requested_at=_NOW)

        outcome = await self.service(drop=_DropRecorder()).purge(tenant_id)

        assert (outcome.status, outcome.reason) == ("skipped", "purge_at_empty")

    async def test_not_due(self) -> None:
        """未到保留期截止时跳过。"""
        tenant_id = await self.seed_deleted("future", purge_at=_NOW + timedelta(days=1))

        outcome = await self.service(drop=_DropRecorder()).purge(tenant_id)

        assert (outcome.status, outcome.reason) == ("skipped", "not_due")


class TestPurge(_PurgeCase):
    """清理成功与部分失败。"""

    async def test_purge_drops_all_services_and_removes_row(self) -> None:
        """逐库删成功 → 删注册行与对照行 → 落 `tenant.purged` 与审计两条事件。"""
        tenant_id = await self.seed_deleted(
            "gone",
            purge_at=_NOW - timedelta(minutes=1),
            db_basis=self.ns.code("gone"),
        )
        drop = _DropRecorder()

        outcome = await self.service(drop=drop).purge(tenant_id)

        assert outcome.status == "purged"
        assert list(outcome.dropped_services) == ["platform", "file"]
        assert await self.row_exists(tenant_id) is False
        assert list(self.outbox.types()) == [PURGED_EVENT, "sys.operation.logged"]

    async def test_purge_partial_failure_keeps_row(self) -> None:
        """任一库删除失败即整体失败、**保留注册行**（重试依据），且不发完成事件。"""
        tenant_id = await self.seed_deleted("half", purge_at=_NOW - timedelta(minutes=1))

        outcome = await self.service(drop=_DropRecorder(failing_service="file")).purge(tenant_id)

        assert outcome.status == "failed"
        assert list(outcome.failed_services) == ["file"]
        assert list(outcome.dropped_services) == ["platform"]
        assert await self.row_exists(tenant_id) is True
        assert list(self.outbox.types()) == []

    async def test_purge_active_row_is_skipped(self) -> None:
        """启用中的租户即使 `purge_at` 已过也不清理（状态是第一道闸）。"""
        row = await seed_tenant(
            self.session,
            code=self.ns.code("alive"),
            status=TENANT_STATUS_ACTIVE,
            purge_at=_NOW - timedelta(days=1),
        )
        await self.session.commit()

        outcome = await self.service(drop=_DropRecorder()).purge(int(row.id))

        assert outcome.status == "skipped"
        assert await self.row_exists(int(row.id)) is True


class TestDropResolution(_PurgeCase):
    """删库执行器解析：注入优先，否则按配置走运维通道。"""

    async def test_requires_settings_without_injected_drop(self) -> None:
        """既无注入执行器、又无应用配置 → 配置错误（装配错误不得静默跳过清理）。"""
        tenant_id = await self.seed_deleted("nodrop", purge_at=_NOW - timedelta(minutes=1))

        with pytest.raises(ConfigError):
            await self.service(settings=False).purge(tenant_id)

    async def test_ops_drop_resolves_each_service_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未注入执行器时按配置解析各服务连接串并走运维通道（删库动作本身以替身承接）。"""
        targets: ConcurrentStableList[str] = ConcurrentStableList()

        async def _fake_drop(target: str) -> bool:
            targets.add(target)
            return True

        def _resolve_target(url: str) -> str:
            """解析目标桩：原样返回连接串（真实实现只做连接串归一）。

            Args:
                url: 连接串。

            Returns:
                str: 连接串。
            """
            return str(url)

        monkeypatch.setattr("bms_tenant.domains.tenant.services.tenant_purge.drop_database", _fake_drop)
        monkeypatch.setattr("bms_tenant.domains.tenant.services.tenant_purge.resolve_target", _resolve_target)
        tenant_id = await self.seed_deleted(
            "ops", purge_at=_NOW - timedelta(minutes=1), db_basis=self.ns.code("opsbasis")
        )
        # 走运维通道解析需要**真实**应用配置（连接串模板由配置派生），故此处不用配置桩。
        service = TenantPurgeService(
            session=self.session,
            outbox=self.outbox,  # type: ignore[arg-type]
            settings=self.app.state.settings,
            services=lambda: ConcurrentStableList(["platform"]),
            drop=None,
            clock=lambda: _NOW,
        )

        outcome = await service.purge(tenant_id)

        assert outcome.status == "purged", outcome
        assert list(outcome.dropped_services) == ["platform"]
        assert list(targets) != []

    async def test_archive_unready_without_settings(self) -> None:
        """无应用配置时归档视为未就绪（不回填保留期）。"""
        await self.seed_deleted("nowiring", deletion_requested_at=_NOW)

        outcome = await self.service(settings=False, drop=_DropRecorder()).scan(
            only_codes=ConcurrentStableList([self.ns.code("nowiring")])
        )

        assert outcome.backfilled == 0

    async def test_default_clock_is_used(self) -> None:
        """不注入时钟时走真实 UTC 时钟（不能因注入缺失而报错）。"""
        real_now = datetime.now(UTC).replace(tzinfo=None)
        tenant_id = await self.seed_deleted("realclock", purge_at=real_now - timedelta(minutes=1))

        outcome = await self.service(drop=_DropRecorder(), clock=False).purge(tenant_id)

        assert outcome.status == "purged", outcome
