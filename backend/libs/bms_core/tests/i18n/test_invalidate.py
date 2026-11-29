"""国际化缓存版本化失效（Kiwi 2907）。

为什么钉住：写路径提交后必须先作废缓存再递增版本，顺序与失败语义都关乎「改完即生效」：
① **先删后增**：`INCR` 放在删除之后，否则并发读会把旧值以新版本号写回成「污染的有效载荷」；
② **清单变更连带失效全部语言包**：切换默认语言会改变所有语言的回退结果，只删清单键不够；
③ **失效失败只告警、不反噬业务写**：缓存是旁路，正确性由版本比对 + TTL 兜底，不能把已提交的业务写
   变成长事务回滚；失败时返回 0（调用方不得以此为业务判据）。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.i18n import invalidate as invalidate_module
from bms_core.i18n.cache import I18nCacheRegion, MemoryI18nCacheRegion
from bms_core.i18n.invalidate import I18nInvalidator, get_i18n_invalidator
from bms_core.i18n.locale import LocaleInfo
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2907)


class _FailingCache(I18nCacheRegion):
    """国际化缓存域替身：语言包删写一律抛错（模拟缓存不可用）。

    `auto_register = False`：业务侧替身，不进插件注册表。
    """

    auto_register = False

    def get(self, key: str) -> object | None:
        """读缓存（本替身不参与同步读）。"""
        del key
        return None

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """写缓存（空操作）。"""
        del key, value, ttl

    def delete(self, key: str) -> bool:
        """删缓存（恒未删到）。"""
        del key
        return False

    def get_global_version(self) -> int:
        """全局版本号恒 0。"""
        return 0


class _SnapshotRegistry(BaseLocaleRegistry):
    """语言清单替身：给定快照，`refresh` 可配置抛错。

    `auto_register = False`：业务侧替身，不进插件注册表。
    """

    auto_register = False

    def __init__(self, *, fail: bool = False) -> None:
        """初始化。

        Args:
            fail: 刷新是否抛错。
        """
        super().__init__()
        self._fail = fail
        self.available: ConcurrentStableList[LocaleInfo] = ConcurrentStableList(
            (LocaleInfo(code="zh-CN", is_default=True), LocaleInfo(code="en-US"))
        )
        self.refresh_calls = 0

    async def list_locales(self, *, enabled_only: bool = False) -> ConcurrentStableList[LocaleInfo]:
        """返回给定快照。

        Args:
            enabled_only: 是否只返回启用语言。

        Returns:
            ConcurrentStableList[LocaleInfo]: 清单条目。
        """
        items = ConcurrentStableList(self.available)
        if enabled_only:
            return ConcurrentStableList(item for item in items if item.enabled)
        return items

    async def refresh(self) -> None:
        """记一次刷新；按配置抛错。

        Raises:
            RuntimeError: 配置为失败时。
        """
        self.refresh_calls += 1
        if self._fail:
            raise RuntimeError("registry down")
        self._replace_snapshot(ConcurrentStableList(self.available))


def _request() -> Any:
    """构造装配态请求对象（需求提供者读 `app.state`）。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class _InvalidateCase(UnitCase):
    """公共前置：真实进程内缓存域 + 可配置清单替身。"""

    async def setup_layer(self) -> None:
        """建缓存域与清单。"""
        await super().setup_layer()
        self.cache = MemoryI18nCacheRegion()

    async def seed_messages(self, locale: str = "zh-CN") -> None:
        """预置一份语言包缓存（供「失效后未命中」断言）。

        Args:
            locale: 语言。
        """
        await self.cache.aset_messages(
            None, locale, ConcurrentStableDict({"common.confirm": "确定"}), version=0, ttl=60
        )


class TestInvalidateMessages(_InvalidateCase):
    """语言包写路径：按语言删缓存并递增版本。"""

    async def test_drops_listed_locales_and_bumps_version(self) -> None:
        """列出的语言缓存被删，版本递增到 1。"""
        await self.seed_messages("zh-CN")
        await self.seed_messages("en-US")
        invalidator = I18nInvalidator(self.cache, _SnapshotRegistry())

        version = await invalidator.invalidate_messages(ConcurrentStableList(("zh-CN",)))

        assert version == 1
        assert await self.cache.aget_messages(None, "zh-CN", version=1) is None
        assert await self.cache.aget_messages(None, "en-US", version=0) is not None

    async def test_explicit_tenant_used_instead_of_context(self) -> None:
        """显式租户优先（不读当前租户上下文）。"""
        invalidator = I18nInvalidator(self.cache, _SnapshotRegistry())

        version = await invalidator.invalidate_messages(ConcurrentStableList(("zh-CN",)), tenant="t-1")

        assert version == 1
        assert await self.cache.aversion("t-1") == 1

    async def test_failure_is_swallowed(self) -> None:
        """缓存不可用时返回 0（不把已提交的业务写拖垮）。"""
        invalidator = I18nInvalidator(_FailingCache(), _SnapshotRegistry())

        version = await invalidator.invalidate_messages(ConcurrentStableList(("zh-CN",)))

        assert version == 0

    async def test_empty_locale_list_still_bumps_version(self) -> None:
        """无受影响语言也不报错（仍递增版本，保证旧载荷自然失效）。"""
        invalidator = I18nInvalidator(self.cache, _SnapshotRegistry())

        assert await invalidator.invalidate_messages(ConcurrentStableList()) == 1


class TestInvalidateAll(_InvalidateCase):
    """清单写路径：刷新快照 + 失效全部语言包 + 删清单。"""

    async def test_refreshes_registry_and_drops_every_locale(self) -> None:
        """先刷新快照，再按快照语言逐个删，最后删清单并递增版本。"""
        await self.seed_messages("zh-CN")
        await self.seed_messages("en-US")
        registry = _SnapshotRegistry()
        invalidator = I18nInvalidator(self.cache, registry)

        version = await invalidator.invalidate_all()

        assert registry.refresh_calls == 1
        assert version == 1
        assert await self.cache.aget_messages(None, "zh-CN", version=0) is None
        assert await self.cache.aget_messages(None, "en-US", version=0) is None

    async def test_drops_locale_list_payload(self) -> None:
        """语言清单载荷同时失效（前端切换语言立刻看到新清单）。"""
        locales: ConcurrentStableList[LocaleInfo] = ConcurrentStableList((LocaleInfo(code="zh-CN"),))
        await self.cache.aset_locales(None, locales, version=0, ttl=60)
        invalidator = I18nInvalidator(self.cache, _SnapshotRegistry())

        await invalidator.invalidate_all()

        assert await self.cache.aget_locales(None, version=1) is None

    async def test_refresh_failure_returns_zero(self) -> None:
        """刷新失败时返回 0（只告警，不抛给业务写）。"""
        invalidator = I18nInvalidator(self.cache, _SnapshotRegistry(fail=True))

        assert await invalidator.invalidate_all() == 0


class TestGetInvalidator(UnitCase):
    """依赖注入提供者：优先取装配实例，否则按配置解析。"""

    def test_prefers_assembled_instances(self) -> None:
        """装配期已登记缓存域与语言清单时直接用（与取数共用同一实例）。"""
        cache = MemoryI18nCacheRegion()
        registry = _SnapshotRegistry()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=Settings(), i18n_cache_region=cache, locale_registry=registry)
            )
        )

        invalidator = get_i18n_invalidator(request)

        assert invalidator._cache is cache
        assert invalidator._registry is registry

    def test_resolves_from_config_when_not_assembled(self) -> None:
        """未登记装配实例时按配置解析（插件键与契约版本原样传出）。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        cache = MemoryI18nCacheRegion()
        registry = _SnapshotRegistry()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return cache if plugin_key == "i18n_cache_region" else registry

        self.monkeypatch.setattr(invalidate_module, "resolve_plugin", _resolve)

        invalidator = get_i18n_invalidator(_request())

        assert invalidator._cache is cache
        assert invalidator._registry is registry
        settings = Settings()
        assert list(calls) == [
            ("i18n_cache_region", settings.i18n_cache_region.provider, I18nCacheRegion.contract_version),
            ("locale_registry", settings.locale_registry.provider, BaseLocaleRegistry.contract_version),
        ]

    def test_ignores_unrelated_state_attribute(self) -> None:
        """装配态属性类型不符时按未装配处理（回落配置解析）。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del provider, expected_version
            calls.add(plugin_key)
            return MemoryI18nCacheRegion() if plugin_key == "i18n_cache_region" else _SnapshotRegistry()

        self.monkeypatch.setattr(invalidate_module, "resolve_plugin", _resolve)
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=Settings(), i18n_cache_region="not-a-region", locale_registry=None)
            )
        )

        get_i18n_invalidator(request)

        assert list(calls) == ["i18n_cache_region", "locale_registry"]
