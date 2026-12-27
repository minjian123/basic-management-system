"""帮助解析与锚点索引读穿三防接入专项（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

import bms_platform.domains.help.services.resolver as resolver_module
from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheGuardOptions
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.context import get_current_tenant
from bms_core.core.exceptions import BizError
from bms_core.db.session import DbSession
from bms_core.help.cache import content_version, encode_help_result, help_resolve_lock_key, resolve_cache_key
from bms_core.help.content import (
    BaseHelpContentResolver,
    HelpAnchorCandidate,
    HelpContentQuery,
    HelpContentResult,
    HelpLevel,
)
from bms_core.help.context import HelpContextInput
from bms_core.help.index import (
    HelpAnchorIndex,
    help_anchor_index_key,
    help_anchor_index_lock_key,
    load_cached_help_anchor_index,
)
from bms_core.help.values import TARGET_TYPE_ACTION
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_platform.domains.help.services.resolver import DatabaseHelpContentResolver
from bms_platform.domains.menu_form.services.help_context import HelpContextService
from tests_support.cases import PlatformDualSessionCase, PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3660)


class _EmptyResolver(BaseHelpContentResolver):
    """内容侧空实现替身（恒未命中）。"""

    auto_register = False

    async def resolve(self, query: HelpContentQuery, *, request: object | None = None) -> HelpContentResult:
        """返回空结果。"""
        del query, request
        return HelpContentResult()


class _FailingCacheRegion(CacheRegion):
    """读写恒抛错的内存替身。"""

    auto_register = False

    @property
    def domain(self) -> str:
        return "help"

    def get(self, key: str) -> object | None:
        del key
        raise OSError("cache down")

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        del key, value, ttl
        raise OSError("cache down")

    def delete(self, key: str) -> bool:
        del key
        raise OSError("cache down")

    def get_global_version(self) -> int:
        return 0


class TestHelpAnchorReadthrough(PlatformDualSessionCase):
    """锚点索引读穿：锁跳过 / 缺失信封 / 脏内层 / 指标 / 服务透传。"""

    async def test_anchor_index_branches(self) -> None:
        """命中 / 脏内层重建 / 缺失信封 / 互斥等待跳过。"""
        cache = MemoryCacheRegion(domain="help")
        builds = 0

        async def _build() -> HelpAnchorIndex:
            nonlocal builds
            builds += 1
            return HelpAnchorIndex()

        first = await load_cached_help_anchor_index(cache, version=0, ttl=60, build=_build)
        second = await load_cached_help_anchor_index(cache, version=0, ttl=60, build=_build)
        assert isinstance(first, HelpAnchorIndex)
        assert isinstance(second, HelpAnchorIndex)
        assert builds == 1

        key = help_anchor_index_key(0)
        cache.set(key, {"v": 0, "missing": False, "value": {"bad": 1}}, 60)
        rebuilt = await load_cached_help_anchor_index(cache, version=0, ttl=60, build=_build)
        assert isinstance(rebuilt, HelpAnchorIndex)
        assert builds == 2
        assert cache.get(key) is None

        cache.set(key, {"v": 0, "missing": True}, 60)
        missing = await load_cached_help_anchor_index(cache, version=0, ttl=60, build=_build)
        assert isinstance(missing, HelpAnchorIndex)
        assert builds == 3

        await cache.adelete(key)
        lock_key = help_anchor_index_lock_key(0)
        assert await cache.aacquire_refill_lock(lock_key, "holder", 60) is True
        metrics = PrometheusMetrics("platform")
        skipped = await load_cached_help_anchor_index(
            cache,
            version=0,
            ttl=60,
            build=_build,
            metrics=metrics,
            options=CacheGuardOptions(lock_wait_seconds=0.0),
        )
        assert isinstance(skipped, HelpAnchorIndex)
        assert builds == 4
        assert cache.get(key) is None
        rendered, _content_type = metrics.render() or (b"", "")
        text = rendered.decode("utf-8")
        assert 'domain="help"' in text
        assert 'result="lock_skip"' in text

    async def test_help_context_service_passes_metrics_and_options(self) -> None:
        """帮助上下文服务透传指标与三防参数（指标域 help）。"""
        cache = MemoryCacheRegion(domain="help")
        metrics = PrometheusMetrics("platform")
        service = HelpContextService(
            session=self.platform_session,
            cache=cache,
            resolver=_EmptyResolver(),
            metrics=metrics,
            options=CacheGuardOptions(jitter_enabled=False),
        )
        response = await service.resolve(HelpContextInput.of(), locale="zh-CN", ttl=60)
        assert response.matched is False
        rendered, _content_type = metrics.render() or (b"", "")
        assert 'domain="help"' in rendered.decode("utf-8")


class _ResolverCase(PlatformTenantDbCase):
    """数据库帮助解析实现用例公共构造。"""

    @asynccontextmanager
    async def _opener(self) -> AsyncGenerator[DbSession]:
        """把用例会话当作解析实现的会话来源。"""
        yield self.session

    def query(self, key: str) -> HelpContentQuery:
        """构造单候选解析请求。"""
        return HelpContentQuery(
            locale="zh-CN",
            candidates=ConcurrentStableFrozenList((HelpAnchorCandidate(level=HelpLevel.ACTION, help_key=key),)),
        )

    def resolver(
        self,
        cache: CacheRegion | None,
        *,
        metrics: object | None = None,
        options: CacheGuardOptions | None = None,
    ) -> DatabaseHelpContentResolver:
        """构造解析实现。"""
        return DatabaseHelpContentResolver(
            session_opener=self._opener,
            cache=cache,
            metrics=cast("Any", metrics),
            options=options,
        )

    async def cached_key(self, cache: CacheRegion, key: str) -> str:
        """取当前租户 / 版本下的解析缓存键。"""
        tenant = get_current_tenant()
        version = await content_version(cache, tenant=tenant)
        return resolve_cache_key(tenant=tenant, version=version, locale="zh-CN", candidates=self.query(key).candidates)


class TestHelpResolverWalkthrough(_ResolverCase):
    """帮助解析读穿：负缓存 / 脏内层 / 互斥跳过 / 懒解析与降级。"""

    async def test_negative_cache_hit_skips_db(self) -> None:
        """首次未匹配返回分类并写缺失信封；第二次命中负缓存返回空结果。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}neg"
        cache = MemoryCacheRegion()
        resolver = self.resolver(cache)
        first = await resolver.resolve(self.query(key))
        second = await resolver.resolve(self.query(key))
        assert not first.matched
        assert first.categories
        assert not second.matched
        assert not second.categories
        stored = cache.get(await self.cached_key(cache, key))
        assert isinstance(stored, dict)
        assert cast("dict[str, Any]", stored)["missing"] is True
        assert int(category.id) > 0

    async def test_dirty_inner_payload_unmatched_and_matched(self) -> None:
        """信封内层脏：未匹配与命中两侧均删键重取后返回正确结果。"""
        category = await self.create_help_category(suffix="cat2")
        unmatched_key = f"platform::::{self.ns.prefix}dirty-unmatched"
        cache = MemoryCacheRegion()
        resolver = self.resolver(cache, options=CacheGuardOptions(jitter_enabled=False))
        cache_key = await self.cached_key(cache, unmatched_key)
        cache.set(cache_key, {"v": 0, "missing": False, "value": {"level": "unknown"}}, 60)
        unmatched = await resolver.resolve(self.query(unmatched_key))
        assert not unmatched.matched
        assert unmatched.categories

        matched_key = f"platform::::{self.ns.prefix}dirty-matched"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, matched_key),)),
        )
        matched_cache_key = await self.cached_key(cache, matched_key)
        cache.set(matched_cache_key, {"v": 0, "missing": False, "value": {"level": "unknown"}}, 60)
        matched = await resolver.resolve(self.query(matched_key))
        assert matched.matched
        assert matched.article is not None

    async def test_lock_skip_fallback_matched_and_unmatched(self) -> None:
        """互斥等待超时直接回源：命中与未匹配两条路径均可返回。"""
        category = await self.create_help_category(suffix="cat3")
        key = f"platform::::{self.ns.prefix}lockskip"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        cache = MemoryCacheRegion()
        resolver = self.resolver(cache, options=CacheGuardOptions(lock_wait_seconds=0.0, jitter_enabled=False))
        query = self.query(key)
        lock_key = help_resolve_lock_key(
            tenant=get_current_tenant(),
            version=await content_version(cache, tenant=get_current_tenant()),
            locale=query.locale,
            candidates=query.candidates,
        )
        assert await cache.aacquire_refill_lock(lock_key, "holder", 60) is True
        matched = await resolver.resolve(query)
        assert matched.matched
        assert cache.get(await self.cached_key(cache, key)) is None

        absent_key = f"platform::::{self.ns.prefix}lockskip-absent"
        absent_query = self.query(absent_key)
        absent_lock = help_resolve_lock_key(
            tenant=get_current_tenant(),
            version=await content_version(cache, tenant=get_current_tenant()),
            locale=absent_query.locale,
            candidates=absent_query.candidates,
        )
        assert await cache.aacquire_refill_lock(absent_lock, "holder", 60) is True
        unmatched = await resolver.resolve(absent_query)
        assert not unmatched.matched
        assert unmatched.categories

    async def test_lazy_metrics_options_and_metric_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """懒解析指标 / 参数成功与失败分支、指标域 help。"""
        category = await self.create_help_category(suffix="cat4")
        key = f"platform::::{self.ns.prefix}metrics"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        cache = MemoryCacheRegion()
        metrics = PrometheusMetrics("platform")

        def _resolve_metrics(
            key_name: str, provider: str | None = None, *, expected_version: str | None = None
        ) -> object:
            del provider, expected_version
            assert key_name == "metrics"
            return metrics

        monkeypatch.setattr(resolver_module, "resolve_plugin", _resolve_metrics)
        lazy = self.resolver(cache)
        lazy._metrics = None
        lazy._options = None
        result = await lazy.resolve(self.query(key))
        assert result.matched
        assert lazy._metrics is metrics
        assert lazy._options is not None
        rendered, _content_type = metrics.render() or (b"", "")
        assert 'domain="help"' in rendered.decode("utf-8")

        def _boom(key_name: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del key_name, provider, expected_version
            raise BizError(10000, "metrics down")

        monkeypatch.setattr(resolver_module, "resolve_plugin", _boom)
        fallback_cache = MemoryCacheRegion()
        fallback = self.resolver(fallback_cache)
        fallback._metrics = None
        fallback._options = None
        absent = await fallback.resolve(self.query(f"platform::::{self.ns.prefix}metric-fail"))
        assert not absent.matched
        assert fallback._metrics is None

        injected_metrics = PrometheusMetrics("platform")
        injected = self.resolver(
            MemoryCacheRegion(),
            metrics=injected_metrics,
            options=CacheGuardOptions(jitter_enabled=False),
        )
        assert (await injected.resolve(self.query(key))).matched

    async def test_cache_failure_degrades_to_direct_query(self) -> None:
        """缓存整体不可用时解析降级直读库（结果正确、不阻断页面）。"""
        category = await self.create_help_category(suffix="cat5")
        key = f"platform::::{self.ns.prefix}broken"
        await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        resolver = self.resolver(_FailingCacheRegion(), options=CacheGuardOptions(jitter_enabled=False))
        result = await resolver.resolve(self.query(key))
        assert result.matched
        assert result.article is not None
        assert encode_help_result(result) is not None
        assert isinstance(help_anchor_index_key(0), str)
        assert isinstance(ConcurrentStableList(), ConcurrentStableList)
