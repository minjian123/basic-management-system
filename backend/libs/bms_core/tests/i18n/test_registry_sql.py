"""语言清单 SQL 实现（Kiwi 2912）。

为什么钉住：语言清单是数据权威侧，读取路径「版本 → 缓存载荷 → 回源 → 回填快照」四处错了都会
让语言解析不可用或读到旧清单：
① 缓存优先但版本不符即未命中（写路径递增版本后旧载荷不能被当命中）；
② 回源后必须**替换进程内快照**（同步解析路径靠它，不刷新就一直是旧清单）；
③ 库空或异常一律降级**种子清单**并告警——语言解析不得因库抖动整体不可用；
④ `version_check=false` 退回纯 TTL（版本恒 0，排障用）。

隔离口径：只读共享租户库（初始化通道已播种语言清单），不插不删清单行。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.config import I18nSettings
from bms_core.db.tenant import current_tenant_id_str
from bms_core.i18n.cache import MemoryI18nCacheRegion
from bms_core.i18n.registry import SEED_DEFAULT_LOCALE
from bms_core.i18n.registry_sql import SqlLocaleRegistry, _query_locales
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter

pytestmark = pytest.mark.kiwi_id(2912)


class _SqlRegistryCase(DbCase):
    """公共前置：路由指向共享租户库引擎，缓存用进程内真实实现。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建路由与缓存，构造清单实现。"""
        await super().setup_layer()
        self.router = ExistingEngineRouter(self.db.bind)
        self.cache = MemoryI18nCacheRegion()
        self.registry = SqlLocaleRegistry(engines=self.router, cache=self.cache)

    def tenant(self) -> str | None:
        """当前用例的租户位（无上下文即全局）。

        Returns:
            str | None: 租户标识。
        """
        return current_tenant_id_str()


class TestListLocales(_SqlRegistryCase):
    """清单查询：缓存优先 + 回源 + 快照替换。"""

    async def test_reads_seeded_locales_from_shared_db(self) -> None:
        """回源读到初始化通道播种的语言清单（按 sort 升序）。"""
        locales = await self.registry.list_locales()

        assert locales
        assert any(item.code == "zh-CN" for item in locales)
        sorts = [item.sort for item in locales]
        assert sorts == sorted(sorts)

    async def test_replaces_snapshot(self) -> None:
        """回源后同步快照可用（语言解析不再回退种子）。"""
        await self.registry.list_locales()

        snapshot = self.registry.snapshot()

        assert snapshot
        assert self.registry.default_locale()
        assert any(item.code == "zh-CN" for item in snapshot)

    async def test_enabled_only_filters(self) -> None:
        """只取启用语言（种子全部启用时数量与全量一致）。"""
        all_locales = await self.registry.list_locales()
        enabled = await self.registry.list_locales(enabled_only=True)

        assert len(enabled) == sum(1 for item in all_locales if item.enabled)

    async def test_second_call_uses_cache(self) -> None:
        """二次查询命中缓存（载荷已写入缓存键）。"""
        await self.registry.list_locales()

        assert await self.cache.aget_locales(self.tenant(), version=0) is not None

        again = await self.registry.list_locales()

        assert again

    async def test_version_is_zero_when_check_disabled(self) -> None:
        """关闭版本校验时版本恒 0（纯 TTL）。"""
        registry = SqlLocaleRegistry(engines=self.router, cache=self.cache, options=I18nSettings(version_check=False))
        await self.cache.aincrease_version(None)

        locales = await registry.list_locales()

        assert locales
        assert await registry._version(None) == 0


class TestRefresh(_SqlRegistryCase):
    """强制回源：写路径后 / 失效端点用。"""

    async def test_refresh_reloads_and_caches(self) -> None:
        """刷新回源并回填缓存与快照。"""
        await self.registry.refresh()

        snapshot = self.registry.snapshot()
        assert snapshot
        assert await self.cache.aget_locales(self.tenant(), version=0) is not None
        assert self.registry.default_locale()

    async def test_refresh_degrades_to_seed_on_failure(self) -> None:
        """回源失败降级种子清单（语言解析仍可用）。"""
        registry = SqlLocaleRegistry(engines=ExistingEngineRouter(self.db.bind, keys=()), cache=self.cache)

        await registry.refresh()

        assert [item.code for item in registry.snapshot()] == ["zh-CN", "en-US"]
        assert registry.default_locale() == SEED_DEFAULT_LOCALE


class TestDegradeAndHelpers(_SqlRegistryCase):
    """降级与内部助手。"""

    async def test_list_locales_degrades_on_failure(self) -> None:
        """库不可用时返回种子清单（不抛错）。"""
        registry = SqlLocaleRegistry(engines=ExistingEngineRouter(self.db.bind, keys=()), cache=self.cache)

        locales = await registry.list_locales()

        assert [item.code for item in locales] == ["zh-CN", "en-US"]

    async def test_exposes_injected_cache(self) -> None:
        """缓存域对外可见（供登记核对与测试）。"""
        assert self.registry.cache is self.cache

    async def test_query_locales_returns_rows(self) -> None:
        """直接查询返回清单条目（共享库已播种）。"""
        rows = await _query_locales(self.db)

        assert rows is not None
        assert all(item.code for item in rows)
