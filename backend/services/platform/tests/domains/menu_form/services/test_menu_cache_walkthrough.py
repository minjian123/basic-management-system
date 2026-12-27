"""菜单快照读穿三防接入专项（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import asyncio

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheGuardOptions
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import BizError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.menu import menu_tree_key, menu_tree_lock_key
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_core.outbox.store import SqlOutboxStore
from bms_platform.domains.menu_form.services.menu import MenuFormService, MenuSnapshot
from bms_platform.wiring import _resolve_readthrough_metrics, build_menu_service
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3660)


class _MenuCacheCase(PlatformDualSessionCase):
    """菜单缓存用例公共构造（独占内存缓存）。"""

    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """备独占内存 Region。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion()

    def service(
        self,
        *,
        metrics: PrometheusMetrics | None = None,
        options: CacheGuardOptions | None = None,
    ) -> MenuFormService:
        """构造菜单服务（可注入指标与三防参数）。"""
        return build_menu_service(
            uow=DbUnitOfWork(self.platform_session),
            outbox=SqlOutboxStore(),
            cache=self.cache,
            metrics=metrics,
            options=options,
        )


class TestMenuCacheWalkthrough(_MenuCacheCase):
    """脏内层 / 缺失信封 / 互斥跳过 / 指标 / 并发单次构建。"""

    async def test_dirty_inner_payload_and_missing_envelope(self) -> None:
        """信封内层非法删键重建；缺失信封直接构建。"""
        service = self.service(options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.0))
        version = await service.version()
        key = menu_tree_key(None, "zh-CN", version)
        self.cache.set(key, {"v": version, "missing": False, "value": "not-a-dict"}, 60)
        snapshot = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        assert isinstance(snapshot, MenuSnapshot)
        assert self.cache.get(key) is None

        self.cache.set(key, {"v": version, "missing": False, "value": {"bad": "shape"}}, 60)
        invalid = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        assert isinstance(invalid, MenuSnapshot)
        assert self.cache.get(key) is None

        self.cache.set(key, {"v": version, "missing": True}, 60)
        fallback = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        assert isinstance(fallback, MenuSnapshot)

    async def test_lock_skip_fallback_and_metrics_domain(self) -> None:
        """锁等待超时走 loader 兜底且不写缓存；指标域为 menu。"""
        metrics = PrometheusMetrics("platform")
        options = CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.0)
        service = self.service(metrics=metrics, options=options)
        version = await service.version()
        key = menu_tree_key(None, "zh-CN", version)
        lock_key = menu_tree_lock_key(None, "zh-CN", version)
        assert await self.cache.aacquire_refill_lock(lock_key, "holder", 60) is True
        snapshot = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        assert isinstance(snapshot, MenuSnapshot)
        assert self.cache.get(key) is None
        rendered, _content_type = metrics.render() or (b"", "")
        text = rendered.decode("utf-8")
        assert 'domain="menu"' in text
        assert 'result="lock_skip"' in text

    async def test_cached_hit_metrics_and_jitter_options(self) -> None:
        """命中缓存后指标记 hit（域 menu），同键只构建一次。"""
        metrics = PrometheusMetrics("platform")
        service = self.service(metrics=metrics, options=CacheGuardOptions(jitter_ratio=0.0))
        first = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        second = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        assert first.version == second.version
        rendered, _content_type = metrics.render() or (b"", "")
        text = rendered.decode("utf-8")
        assert 'domain="menu"' in text
        assert 'result="hit"' in text

    async def test_concurrent_loads_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同键并发首次未命中仅构建一次。"""
        service = self.service(options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.05))
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0
        snapshot = MenuSnapshot(
            locale="zh-CN", version=0, permission_codes=ConcurrentStableList(), menus=ConcurrentStableList()
        )

        async def _build(*, locale: str, version: int) -> MenuSnapshot:
            nonlocal calls
            del locale, version
            calls += 1
            entered.set()
            await release.wait()
            return snapshot

        monkeypatch.setattr(service, "_build_snapshot", _build)
        first = asyncio.create_task(service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60))
        await entered.wait()
        second = asyncio.create_task(service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60))
        release.set()
        results = await asyncio.gather(first, second)
        assert [item.version for item in results] == [0, 0]
        assert calls == 1

    def test_resolve_metrics_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装配指标解析：显式注入优先；插件解析失败降级 None。"""

        def _raise(*args: object, **kwargs: object) -> object:
            del args, kwargs
            raise BizError(10000, "metrics down")

        monkeypatch.setattr("bms_platform.wiring.resolve_plugin", _raise)
        sentinel = PrometheusMetrics("platform")
        assert _resolve_readthrough_metrics(sentinel) is sentinel
        assert _resolve_readthrough_metrics(None) is None
