"""缓存管理统计 / 清理 / 刷新 9 域专项回归（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

from typing import Any, cast

import fakeredis.aioredis
import pytest

from bms_core.cache.admin import (
    CACHE_REFRESH_DOMAINS,
    CacheAdminClient,
    build_domain_version_keys,
    classify_key_domain,
    is_skipped_domain_key,
)
from bms_core.cache.base import build_cache_key
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheReadResult, CacheReadState, CacheReadThrough
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.db.tenant_registry import tenant_version_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3660)

_TENANT = "t1"


class _InfoRedis:
    """补齐 fakeredis 未实现的 INFO 命令包装。"""

    def __init__(self, inner: fakeredis.aioredis.FakeRedis) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> object:
        """把其余命令转发给内层 fake 客户端。"""
        return getattr(self._inner, name)

    async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
        """返回固定内存统计映射。"""
        del args, kwargs
        return ConcurrentStableDict(
            {
                "used_memory": 2048,
                "used_memory_human": "2.00K",
                "maxmemory": 0,
                "maxmemory_human": "0B",
                "maxmemory_policy": "noeviction",
            }
        )


class TestNineDomainAdmin(UnitCase):
    """9 个热数据刷新域的清理跳过 / 刷新版本键 / 统计归类。"""

    admin: CacheAdminClient
    redis: fakeredis.aioredis.FakeRedis

    async def setup_layer(self) -> None:
        """建假客户端与管理辅助。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.admin = CacheAdminClient(cast("Any", _InfoRedis(self.redis)), key_prefix="bms")

    async def cleanup_layer(self) -> None:
        """清空并关闭假客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()

    async def test_clean_skips_version_and_lock_keys_for_all_nine_domains(self) -> None:
        """每个刷新域只删普通键，版本键（含 menu 双版本）与 `lock:*` 键保留并计数。"""
        for domain in CACHE_REFRESH_DOMAINS:
            version_keys = build_domain_version_keys(domain, tenant=_TENANT)
            for key in version_keys:
                await self.redis.set(key, "1")
            data_key = build_cache_key(tenant=_TENANT, domain=domain, business_key="data:1")
            lock_key = build_cache_key(tenant=_TENANT, domain=domain, business_key="lock:item")
            await self.redis.set(data_key, "v")
            await self.redis.set(lock_key, "token")
            assert is_skipped_domain_key(lock_key, key_prefix="bms") is True

            result = await self.admin.clean_domain(domain, tenant=_TENANT)

            assert result.deleted == 1
            assert await self.redis.exists(data_key) == 0
            assert await self.redis.exists(lock_key) == 1
            for key in version_keys:
                assert await self.redis.exists(key) == 1
            assert result.skipped == sum(1 for key in version_keys if f":{domain}:" in key) + 1

    async def test_stats_counts_all_nine_domains_including_locks(self) -> None:
        """统计按域归类，锁键与版本键计入对应域。"""
        for domain in CACHE_REFRESH_DOMAINS:
            await self.redis.set(build_cache_key(tenant=_TENANT, domain=domain, business_key="data:1"), "v")
            await self.redis.set(build_cache_key(tenant=_TENANT, domain=domain, business_key="lock:item"), "token")
        snapshot = await self.admin.stats(tenant=_TENANT)
        counts = {item.domain: item.key_count for item in snapshot.domains}
        for domain in CACHE_REFRESH_DOMAINS:
            assert counts.get(domain) == 2
        assert classify_key_domain(f"bms:{_TENANT}:dashboard:lock:item", key_prefix="bms") == "dashboard"

    async def test_refresh_bumps_version_keys_for_all_nine_domains(self) -> None:
        """刷新递增 9 域版本键（menu 双版本）；锁键不被误删。"""
        for domain in CACHE_REFRESH_DOMAINS:
            keys = build_domain_version_keys(domain, tenant=_TENANT)
            for key in keys:
                await self.redis.set(key, "4")
            lock_key = build_cache_key(tenant=_TENANT, domain=domain, business_key="lock:item")
            await self.redis.set(lock_key, "token")
            version = await self.admin.bump_domain_version(domain, tenant=_TENANT)
            assert version == 5
            for key in keys:
                assert await self.redis.get(key) == "5"
            assert await self.redis.exists(lock_key) == 1


class TestReadThroughRefreshInvalidation(UnitCase):
    """刷新版本后旧读穿信封版本不符失效（重新回源）。"""

    async def test_tenant_envelope_invalidated_after_version_bump(self) -> None:
        """租户域版本递增后旧信封（v=0）按未命中重取并写新版本。"""
        cache = MemoryCacheRegion(domain="tenant")
        readthrough = CacheReadThrough(cache=cache, domain="tenant")
        loads = 0

        async def _loader() -> object | None:
            nonlocal loads
            loads += 1
            return {"code": "demo", "round": loads}

        key = build_cache_key(tenant=None, domain="tenant", business_key="code:demo")
        lock_key = build_cache_key(tenant=None, domain="tenant", business_key="lock:code:demo")
        first = await readthrough.fetch(key=key, lock_key=lock_key, loader=_loader, ttl=60, version=0)
        assert first.state == CacheReadState.LOADED
        assert await cache.aget(tenant_version_key()) is None
        await cache.aincrease(tenant_version_key())
        version = await cache.aget(tenant_version_key())
        assert isinstance(version, int) and version == 1
        second = await readthrough.fetch(key=key, lock_key=lock_key, loader=_loader, ttl=60, version=version)
        assert second.state == CacheReadState.LOADED
        assert second.value == {"code": "demo", "round": 2}
        assert loads == 2
        cached = await cache.aget(key)
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["v"] == 1
        assert CacheReadResult(state=first.state, value=first.value).state == CacheReadState.LOADED
