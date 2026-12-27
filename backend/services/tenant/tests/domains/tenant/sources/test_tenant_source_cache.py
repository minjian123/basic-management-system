"""本地租户源读穿三防接入专项（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheGuardOptions
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import MultipleActiveTenantsError, TenantNotFoundError, TenantSuspendedError
from bms_core.db.tenant_registry import snapshot_cache_key, tenant_lock_key, tenant_version_key
from bms_core.db.tenant_source import build_tenant_lookup
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE, TENANT_STATUS_SUSPENDED
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from bms_tenant.domains.tenant.sources.tenant_source import (
    LOCAL_TENANT_SOURCE,
    LocalTenantSource,
    register_local_tenant_source,
)
from tests_support.service_cases import TenantDbCase
from tests_support.tenant import seed_tenant

pytestmark = pytest.mark.kiwi_id(3660)


class _FailVersionCache(MemoryCacheRegion):
    """版本键读取抛错的内存区域替身。"""

    auto_register = False

    async def aget(self, key: str) -> object | None:
        """版本键读抛错，其余委托内存区域。"""
        if key == tenant_version_key():
            raise OSError("version down")
        return await super().aget(key)


class _BumpFailCache(MemoryCacheRegion):
    """版本键递增抛错的内存区域替身。"""

    auto_register = False

    async def aincrease(self, key: str) -> int:
        """递增抛错。"""
        del key
        raise OSError("bump down")


class _SourceCacheCase(TenantDbCase):
    """带独立内存缓存的本地租户源用例基类。"""

    cache: MemoryCacheRegion
    source: LocalTenantSource

    async def setup_layer(self) -> None:
        """开共享库真引擎并构造缓存与租户源。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion(domain="tenant")
        self.source = LocalTenantSource(self.engines, cache=self.cache, cache_ttl=60)

    async def seed_active(self, suffix: str, *, domain: str | None = None, db_basis: str | None = None) -> int:
        """造一条启用租户并提交。"""
        row = await seed_tenant(
            self.session,
            code=self.ns.code(suffix),
            domain=domain,
            status=TENANT_STATUS_ACTIVE,
            db_basis=db_basis,
        )
        await self.session.commit()
        return int(row.id)


class TestLocalNegativeCacheAndVersion(_SourceCacheCase):
    """未知租户负缓存、版本递增失效与版本读取降级。"""

    async def test_unknown_tenant_negative_cache_then_version_bump(self) -> None:
        """未知租户写缺失信封；行补齐后不递增版本仍命中负缓存，递增后才回源。"""
        code = self.ns.code("neg")
        with pytest.raises(TenantNotFoundError):
            await self.source.by_code(code)
        cached = self.cache.get(snapshot_cache_key("code", code))
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["missing"] is True
        await self.seed_active("neg")
        with pytest.raises(TenantNotFoundError):
            await self.source.by_code(code)
        assert await self.source.bump_version() == 1
        context = await self.source.by_code(code)
        assert context.code == code
        assert await self.cache.aget(tenant_version_key()) == 1

    async def test_version_read_and_bump_failures_degrade(self) -> None:
        """版本读 / 递增异常降级；无缓存递增返回 0；非法版本按 0。"""
        await self.seed_active("degrade")
        failing = _FailVersionCache(domain="tenant")
        source = LocalTenantSource(self.engines, cache=failing)
        assert await source._version() == 0
        assert (await source.by_code(self.ns.code("degrade"))).code == self.ns.code("degrade")
        bump_fail = _BumpFailCache(domain="tenant")
        assert await LocalTenantSource(self.engines, cache=bump_fail).bump_version() == 0
        assert await LocalTenantSource(self.engines).bump_version() == 0
        self.cache.set(tenant_version_key(), "bad", 60)
        assert await self.source._version() == 0
        self.cache.set(tenant_version_key(), True, 60)
        assert await self.source._version() == 0

    async def test_dirty_payload_and_missing_envelope(self) -> None:
        """脏内层删键重取；缺失信封直接命中负缓存。"""
        await self.seed_active("dirty")
        key = snapshot_cache_key("code", self.ns.code("dirty"))
        self.cache.set(key, {"v": 0, "missing": False, "value": "not-a-mapping"}, 60)
        assert (await self.source.by_code(self.ns.code("dirty"))).code == self.ns.code("dirty")
        self.cache.set(key, {"v": 0, "missing": False, "value": {"name": "无编码"}}, 60)
        assert (await self.source.by_code(self.ns.code("dirty"))).code == self.ns.code("dirty")
        absent_key = snapshot_cache_key("code", self.ns.code("absent"))
        self.cache.set(absent_key, {"v": 0, "missing": True}, 60)
        with pytest.raises(TenantNotFoundError):
            await self.source.by_code(self.ns.code("absent"))

    def test_decode_helpers_branches(self) -> None:
        """快照 / 清单解码器各脏分支。"""
        assert self.source._snapshot_of("x") is None
        assert self.source._snapshot_of({"name": "无编码"}) is None
        assert self.source._snapshot_of({"code": "demo"}) is not None
        assert self.source._list_contexts("x") is None
        assert self.source._list_contexts({"items": "x"}) is None
        assert self.source._list_contexts({"items": ["x"]}) is None
        assert self.source._list_contexts({"items": [{"name": "无编码"}]}) is None
        assert self.source._list_contexts({"items": [{"code": "demo"}]}) is not None


class TestLocalSingleActiveAndDirectory(_SourceCacheCase):
    """单一启用租户与启用清单读穿接入。"""

    async def test_single_active_negative_then_positive_after_bump(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """无启用租户写负缓存；补齐后需递增版本才返回上下文。"""
        rows: ConcurrentStableList[object] = ConcurrentStableList()

        async def _rows(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            del limit
            return rows

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _rows)
        assert await self.source.single_active() is None
        assert await self.source.single_active() is None
        tenant_id = await self.seed_active("single")
        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        rows.add(row)
        assert await self.source.single_active() is None
        assert await self.source.bump_version() == 1
        context = await self.source.single_active()
        assert context is not None
        assert context.tenant_id == tenant_id
        cached = self.cache.get(snapshot_cache_key("default", "active"))
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["missing"] is False

    async def test_single_active_dirty_payload_and_lock_skip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """脏内层重取；互斥等待跳过时兜底 loader 不写缓存。"""
        tenant_id = await self.seed_active("single2")
        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None

        async def _rows(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            del limit
            return ConcurrentStableList([row])

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _rows)
        await self.source.single_active()
        key = snapshot_cache_key("default", "active")
        self.cache.set(key, {"v": 0, "missing": False, "value": "x"}, 60)
        assert await self.source.single_active() is not None

        lock_key = tenant_lock_key("default", "active")
        await self.cache.adelete(key)
        assert await self.cache.aacquire_refill_lock(lock_key, "holder", 60) is True
        skip_source = LocalTenantSource(
            self.engines, cache=self.cache, options=CacheGuardOptions(lock_wait_seconds=0.0)
        )
        assert await skip_source.single_active() is not None
        assert self.cache.get(key) is None

    async def test_single_active_without_cache_and_async_bootstrap_bump(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """无缓存单一启用租户直查；平台租户引导等待异步版本递增。"""
        from types import SimpleNamespace

        import bms_tenant.domains.tenant.services.platform_tenant as platform_tenant_module
        from bms_core.core.concurrent import ConcurrentStableList
        from bms_core.db.session import SessionFactory
        from bms_tenant.domains.tenant.services.platform_tenant import ensure_platform_tenant

        tenant_id = await self.seed_active("bare-single")
        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None

        async def _rows(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            del limit
            return ConcurrentStableList([row])

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _rows)
        bare = LocalTenantSource(self.engines)
        context = await bare.single_active()
        assert context is not None and context.tenant_id == tenant_id

        invalidated: ConcurrentStableList[str] = ConcurrentStableList()
        bumped: ConcurrentStableList[int] = ConcurrentStableList()

        class _AsyncSource:
            async def invalidate(self, code: str | None = None, *, domain: str | None = None) -> None:
                del domain
                invalidated.add(code or "")

            async def bump_version(self) -> int:
                bumped.add(1)
                return 1

        async def _created(**kwargs: object) -> bool:
            del kwargs
            return True

        monkeypatch.setattr(platform_tenant_module, "ensure_platform_tenant_row", _created)
        source = _AsyncSource()
        app = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(
                    platform_tenant=SimpleNamespace(auto_bootstrap=True, code=self.ns.code("plat"))
                ),
                engine_registry=self.engines,
                session_factory=SessionFactory(),
                service_client=SimpleNamespace(),
                cache=None,
                outbox_store=SimpleNamespace(),
                tenant_source=source,
            )
        )
        await ensure_platform_tenant(cast("Any", app))
        assert list(invalidated) == [self.ns.code("plat")]
        assert list(bumped) == [1]

    async def test_single_active_multiple_raises_and_not_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """多个启用租户抛 80004 且不写负缓存。"""
        first = await self.seed_active("m1")
        second = await self.seed_active("m2")
        rows: ConcurrentStableList[object] = ConcurrentStableList()
        for tenant_id in (first, second):
            row = await TenantRegistryRepository(self.session).by_id(tenant_id)
            assert row is not None
            rows.add(row)

        async def _rows(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            del limit
            return rows

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _rows)
        with pytest.raises(MultipleActiveTenantsError):
            await self.source.single_active()
        assert self.cache.get(snapshot_cache_key("default", "active")) is None

    async def test_active_tenants_cached_negative_dirty_and_no_cache(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """启用清单：有缓存命中 / 空清单负缓存 / 脏内层重取 / 无缓存直查。"""
        tenant_id = await self.seed_active("dir")
        contexts = await self.source.active_tenants()
        assert any(ctx.tenant_id == tenant_id for ctx in contexts)
        key = snapshot_cache_key("default", "active-list")
        assert isinstance(self.cache.get(key), dict)

        self.cache.set(key, {"v": 0, "missing": False, "value": "not-a-mapping"}, 60)
        contexts = await self.source.active_tenants()
        assert any(ctx.tenant_id == tenant_id for ctx in contexts)
        self.cache.set(key, {"v": 0, "missing": False, "value": {"items": ["x"]}}, 60)
        assert len(await self.source.active_tenants()) >= 1

        rows: ConcurrentStableList[object] = ConcurrentStableList()

        async def _empty(_self: TenantRegistryRepository) -> ConcurrentStableList[object]:
            return rows

        monkeypatch.setattr(TenantRegistryRepository, "active_all", _empty)
        await self.source.bump_version()
        assert await self.source.active_tenants() == ConcurrentStableList()
        assert cast("dict[str, Any]", self.cache.get(key))["missing"] is True
        bare = LocalTenantSource(self.engines)
        assert await bare.active_tenants() == ConcurrentStableList()

    async def test_active_tenants_lock_skip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """清单互斥等待跳过时兜底 loader 不写缓存。"""
        await self.seed_active("dir-lock")
        lock_key = tenant_lock_key("default", "active-list")
        assert await self.cache.aacquire_refill_lock(lock_key, "holder", 60) is True
        source = LocalTenantSource(self.engines, cache=self.cache, options=CacheGuardOptions(lock_wait_seconds=0.0))
        contexts = await source.active_tenants()
        assert len(contexts) >= 1
        assert self.cache.get(snapshot_cache_key("default", "active-list")) is None


class TestLocalMetricsAndRegistration(_SourceCacheCase):
    """本地租户源指标域标签与装配工厂注入。"""

    async def test_metrics_domain_and_factory_injection(self) -> None:
        """指标域为 tenant；工厂接收 metrics 并注入读穿辅助。"""
        await self.seed_active("metric")
        metrics = PrometheusMetrics("platform")
        source = LocalTenantSource(self.engines, cache=MemoryCacheRegion(domain="tenant"), metrics=metrics)
        await source.by_code(self.ns.code("metric"))
        rendered, _content_type = metrics.render() or (b"", "")
        assert 'domain="tenant"' in rendered.decode("utf-8")

        register_local_tenant_source()
        built = build_tenant_lookup(
            LOCAL_TENANT_SOURCE,
            settings=get_settings(),
            registry=self.engines,
            cache=self.cache,
            session_factory=None,
            metrics=metrics,
        )
        assert isinstance(built, LocalTenantSource)

    async def test_suspended_and_readonly_semantics_unchanged(self) -> None:
        """停用租户默认拒绝、只读通道返回上下文；停用快照可缓存但状态语义不变。"""
        row = await seed_tenant(self.session, code=self.ns.code("sus"), status=TENANT_STATUS_SUSPENDED)
        await self.session.commit()
        with pytest.raises(TenantSuspendedError):
            await self.source.by_code(self.ns.code("sus"))
        context = await self.source.by_code(self.ns.code("sus"), readonly=True)
        assert context.tenant_id == int(row.id)
        assert context.status == TENANT_STATUS_SUSPENDED
