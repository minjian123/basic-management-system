"""缓存分域契约与依赖注入（Kiwi 2804）：key 口径 / 版本陈旧 / 异步默认实现 / 提供者。

为什么钉住：key 口径是「多实例共享同一 Redis 不串域」的唯一约束——租户位写成固定串会让 A 租户
读到 B 租户的缓存（跨租户数据泄露），域位写错会让字典与参数互相覆盖。版本陈旧判定则是「写方
失效后其它节点下次读就生效」的依据；异步默认实现若不自增版本号键，失效就退化成「只能等 TTL」。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.cache.base import (
    CACHE_KEY_PREFIX,
    GLOBAL_TENANT,
    CacheRegion,
    build_cache_key,
    get_cache_region,
)
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2804)


class TestKeyRules(UnitCase):
    """key 口径与派生判定。"""

    def test_builds_global_and_tenant_keys(self) -> None:
        """无租户位落 `global`，有租户位原样落；前缀与全局位常量就位。"""
        assert build_cache_key(tenant=None, domain="dict", business_key="role") == "bms:global:dict:role"
        assert build_cache_key(tenant="t1", domain="dict", business_key="role") == "bms:t1:dict:role"
        assert (CACHE_KEY_PREFIX, GLOBAL_TENANT) == ("bms", "global")

    def test_region_builds_key_from_own_domain(self) -> None:
        """Region 按自身域简称拼 key，租户位可缺省。"""
        region = MemoryCacheRegion(domain="dict")

        assert region.build_key("role") == "bms:global:dict:role"
        assert region.build_key("role", tenant="t1") == "bms:t1:dict:role"

    def test_stale_compares_recorded_version(self) -> None:
        """记录版本与当前全局版本不一致即陈旧（相等为新鲜）。"""
        region = MemoryCacheRegion()

        assert region.is_stale("k", 0) is False
        region.bump_version()

        assert region.is_stale("k", 0) is True
        assert region.is_stale("k", 1) is False

    def test_contract_defaults(self) -> None:
        """契约默认值：键名 / 插件键 / 缺省 TTL。"""
        assert (CacheRegion.key, CacheRegion.plugin_key) == ("cache", "cache")
        assert CacheRegion.default_ttl == 300


class TestAsyncDefaults(UnitCase):
    """异步默认实现：委托同步读写与原子自增。"""

    async def test_async_methods_delegate_to_sync(self) -> None:
        """异步读写删走同步实现；删两次第二次为假（未命中）。"""
        region = MemoryCacheRegion()

        await region.aset("k", "v", 30)
        assert await region.aget("k") == "v"
        assert await region.adelete("k") is True
        assert await region.aget("k") is None
        assert await region.adelete("k") is False

    async def test_increase_counts_up_without_expiry(self) -> None:
        """计数器从 1 起逐次自增，且写入不带过期（版本号不得到期回退）。"""
        region = MemoryCacheRegion()

        assert await region.aincrease("c") == 1
        assert await region.aincrease("c") == 2
        assert region.get("c") == 2

    async def test_increase_restarts_from_dirty_value(self) -> None:
        """既有值不是整数时从 1 重新计数（脏值不参与自增）。"""
        region = MemoryCacheRegion()
        region.set("c", "dirty")

        assert await region.aincrease("c") == 1


class TestProvider(UnitCase):
    """依赖注入提供者：装配实例优先，未装配回落注册表。"""

    def test_prefers_assembled_instance(self) -> None:
        """应用状态上有装配实例时直接返回它。"""
        assembled = MemoryCacheRegion()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings(), cache=assembled)))

        assert get_cache_region(cast("Any", request)) is assembled

    def test_falls_back_to_registry(self) -> None:
        """未装配时按配置的实现名解析，并按契约版本校验。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr("bms_core.cache.base.resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_cache_region(cast("Any", request)) is sentinel
        assert calls.get("args") == ("cache", settings.cache.provider, CacheRegion.contract_version)
