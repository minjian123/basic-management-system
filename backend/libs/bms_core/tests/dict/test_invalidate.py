"""字典版本化失效器（Kiwi 2770）：按语言删键 + 递增版本、开关与失败不反噬。

为什么钉住：所有者域写完字典数据后必须「变更可见即作废」——先删类型键与 id 子集键、再 `INCR` 版本键；
顺序反了会让并发读把旧条目以新版本号写回缓存。正确性其实靠版本键（跨实例），删除只是省重算，
所以 Redis 抖动时失效失败必须**只告警**，不能把一次缓存故障变成业务写失败。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.dict import invalidate as invalidate_module
from bms_core.dict.base import DictCacheRegion
from bms_core.dict.cache import MemoryDictCacheRegion
from bms_core.dict.invalidate import DictInvalidator, get_dict_invalidator
from bms_core.i18n.base import SUPPORTED_LOCALES
from bms_core.i18n.locale import LocaleInfo
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2770)


class _LocaleRegistry(BaseLocaleRegistry):
    """按给定语言码回源的注册表（含停用语言）。"""

    auto_register = False

    def __init__(self, codes: ConcurrentStableList[str]) -> None:
        super().__init__()
        self._codes = codes

    async def list_locales(self, *, enabled_only: bool = False) -> ConcurrentStableList[LocaleInfo]:
        """返回快照（忽略启用过滤，供失效遍历用）。"""
        del enabled_only
        return self.snapshot()

    async def refresh(self) -> None:
        """按给定语言码替换快照。"""
        self._replace_snapshot(ConcurrentStableList(LocaleInfo(code=code) for code in self._codes))


class _EmptySnapshotRegistry(BaseLocaleRegistry):
    """快照恒为空的注册表（覆盖「已登记语言集合为空」的回退分支）。"""

    auto_register = False

    async def list_locales(self, *, enabled_only: bool = False) -> ConcurrentStableList[LocaleInfo]:
        """恒空清单。"""
        del enabled_only
        return ConcurrentStableList()

    async def refresh(self) -> None:
        """空快照（不回退种子）。"""

    def snapshot(self) -> ConcurrentStableList[LocaleInfo]:
        """恒空快照（不走上层回退）。"""
        return ConcurrentStableList()


class _FailingRegion(MemoryDictCacheRegion):
    """删除类型键即抛错的缓存域（模拟 Redis 抖动）。"""

    async def adrop_type(self, tenant: str | None, locale: str, data_source_key: str) -> None:
        """恒抛运行错误。"""
        del tenant, locale, data_source_key
        raise RuntimeError("redis down")


class TestLocales(UnitCase):
    """失效语言集合：注册表优先，空快照回退种子常量。"""

    async def test_falls_back_to_seed_locales(self) -> None:
        """无注册表时用种子语言清单。"""
        invalidator = DictInvalidator(MemoryDictCacheRegion())

        assert list(invalidator.locales) == list(SUPPORTED_LOCALES)

    async def test_uses_registered_locales(self) -> None:
        """注册表有快照时按其全部语言（含停用）遍历。"""
        registry = _LocaleRegistry(ConcurrentStableList(("zh-CN", "en-US", "ar-SA")))
        await registry.refresh()

        invalidator = DictInvalidator(MemoryDictCacheRegion(), registry=registry)

        assert sorted(invalidator.locales) == sorted(["zh-CN", "en-US", "ar-SA"])

    async def test_empty_snapshot_falls_back(self) -> None:
        """注册表尚未回源（空快照）时回退种子清单。"""
        invalidator = DictInvalidator(MemoryDictCacheRegion(), registry=_LocaleRegistry(ConcurrentStableList(())))

        assert list(invalidator.locales) == list(SUPPORTED_LOCALES)

    async def test_registry_returning_empty_locales_falls_back(self) -> None:
        """注册表自报语言集合为空时同样回退种子清单（防御分支）。"""
        invalidator = DictInvalidator(MemoryDictCacheRegion(), registry=_EmptySnapshotRegistry())

        assert list(invalidator.locales) == list(SUPPORTED_LOCALES)


class TestInvalidate(UnitCase):
    """失效动作：删类型键与子集键、递增版本、开关与异常。"""

    async def test_deletes_keys_for_every_locale_and_bumps_version(self) -> None:
        """每种支持语言的类型键与子集键都被删，版本键递增并返回新版本。"""
        cache = MemoryDictCacheRegion()
        for locale in SUPPORTED_LOCALES:
            await cache.aset_type("t1", locale, "role", {"items": []})
            await cache.aset_id_subset("t1", locale, "role", ConcurrentStableDict({1: "甲"}))
        invalidator = DictInvalidator(cache)

        version = await invalidator.invalidate(ConcurrentStableList(("role",)), tenant="t1")

        assert version == 1
        for locale in SUPPORTED_LOCALES:
            assert await cache.aget_type("t1", locale, "role") is None
            assert dict(await cache.aid_subset("t1", locale, "role", ConcurrentStableList((1,)))) == {}

    async def test_empty_keys_and_disabled_switch_are_noop(self) -> None:
        """无 key 或开关关闭即不递增版本（调用方不以返回值为业务判据）。"""
        cache = MemoryDictCacheRegion()

        assert await DictInvalidator(cache).invalidate(ConcurrentStableList(())) == 0
        assert await DictInvalidator(cache, enabled=False).invalidate(ConcurrentStableList(("role",))) == 0
        assert await cache.aversion(None) == 0
        assert DictInvalidator(cache).enabled is True

    async def test_failure_only_warns(self) -> None:
        """缓存故障时返回 0 且不抛错（版本比对与 TTL 兜底正确性）。"""
        version = await DictInvalidator(_FailingRegion()).invalidate(ConcurrentStableList(("role",)))

        assert version == 0

    async def test_default_tenant_uses_context(self) -> None:
        """未显式给租户时取当前上下文租户位（无上下文即全局位）。"""
        cache = MemoryDictCacheRegion()
        await cache.aset_type(None, "zh-CN", "role", {"items": []}, 60)

        await DictInvalidator(cache).invalidate(ConcurrentStableList(("role",)))

        assert await cache.aget_type(None, "zh-CN", "role") is None
        assert await cache.aversion(None) == 1


class TestProvider(UnitCase):
    """依赖注入提供者：与取数共用同一缓存域，开关取配置。"""

    def test_provider_binds_cache_and_switch(self) -> None:
        """按 `dict_cache_region.provider` 取缓存域，开关取 `[dict].invalidate_on_write`。"""
        cache = MemoryDictCacheRegion()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return cache

        self.monkeypatch.setattr(invalidate_module, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"dict": {"invalidate_on_write": False}})
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings, locale_registry=None)))

        invalidator = get_dict_invalidator(cast("Any", request))

        assert invalidator.enabled is False
        assert list(calls) == [
            ("dict_cache_region", settings.dict_cache_region.provider, DictCacheRegion.contract_version)
        ]

    async def test_provider_picks_registry_from_app_state(self) -> None:
        """装配态存在语言注册表时把它交给失效器（按已登记语言遍历）。"""
        cache = MemoryDictCacheRegion()
        registry = _LocaleRegistry(ConcurrentStableList(("zh-CN",)))
        await registry.refresh()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del plugin_key, provider, expected_version
            return cache

        self.monkeypatch.setattr(invalidate_module, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(settings=settings, locale_registry=registry))
        )

        invalidator: Any = get_dict_invalidator(cast("Any", request))

        assert list(invalidator.locales) == ["zh-CN"]
