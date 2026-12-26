"""数据源统一出口（Kiwi 2772）：登记路由、版本三态、缓存与过滤、翻译共用缓存。

为什么钉住：所有字典取数都经这一层路由，四条口径错一条就出线上问题：① 未登记 / 停用 / 无提供者
一律空结果（版本 0、`items=()`），与空实现同语义；② `items=None` 只表示版本一致；③ 带过滤条件的
读**不进缓存**（否则过滤结果被当成整类型快照，之后所有调用都少条目）；④ 提供者异常只在调用边界兜底
且失败结果不写缓存（不把一次故障固化一个 TTL）。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOptionalMemberAccess=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.datasource.base import BaseDictDataSource, DataSourceItem
from bms_core.datasource.registry import DataSourceRecord, DataSourceRegistry
from bms_core.dict import outlet as outlet_module
from bms_core.dict.base import (
    DictBatchQuery,
    DictItem,
    DictOptions,
    DictQuery,
    DictTranslateQuery,
    current_dict_locale,
)
from bms_core.dict.cache import MemoryDictCacheRegion
from bms_core.dict.outlet import (
    DataSourceOutlet,
    EmptyDictDataSource,
    RoutedDataSource,
    RoutedDictTranslator,
    build_data_source_outlet,
    register_data_source,
    registered_data_sources,
)
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2772)


def _item(item_id: int, label: str, *, parent: int | None = None) -> DataSourceItem:
    """构造通用条目。

    Args:
        item_id: 条目主键。
        label: 标签。
        parent: 上级条目 ID。

    Returns:
        DataSourceItem: 通用条目。
    """
    return DataSourceItem(
        id=item_id,
        value=f"v{item_id}",
        label=label,
        code=f"c{item_id}",
        parent_id=parent,
        sort=item_id,
    )


class _Provider(BaseDictDataSource):
    """按预设条目回包的提供者（记录每次取数入参）。"""

    def __init__(
        self,
        *,
        data_source: str = "ds-1",
        items: ConcurrentStableList[DataSourceItem] | None = None,
        raises: bool = False,
    ) -> None:
        self._data_source = data_source
        self._items = items if items is not None else ConcurrentStableList()
        self._raises = raises
        self.calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    @property
    def data_source(self) -> str:
        """数据出口标识。"""
        return self._data_source

    async def load(self, data_source_key: str, locale: str) -> ConcurrentStableList[DataSourceItem]:
        """记录入参并回包（可配置抛错）。"""
        self.calls.append((data_source_key, locale))
        if self._raises:
            raise RuntimeError("字典表不可用")
        return ConcurrentStableList(self._items)


def _outlet(*, status: str = "enabled", data_source: str = "ds-1", provider: object | None = None) -> DataSourceOutlet:
    """构造一个登记项 + 一个提供者的出口。

    Args:
        status: 登记项状态。
        data_source: 登记项的数据出口标识。
        provider: 提供者实例（None 表示不注册提供者）。

    Returns:
        DataSourceOutlet: 出口。
    """
    records = ConcurrentStableList(
        (DataSourceRecord(data_source_key="role", name="角色", data_source=data_source, status=status),)
    )
    providers: ConcurrentStableDict[str, BaseDictDataSource] = ConcurrentStableDict()
    if provider is not None:
        providers.set("ds-1", provider)  # pyright: ignore[reportArgumentType]
    return DataSourceOutlet(DataSourceRegistry(records), providers)  # pyright: ignore[reportArgumentType]


class TestOutlet(UnitCase):
    """登记路由：未登记 / 停用 / 无提供者一律不解析。"""

    async def test_resolves_only_enabled_registered_with_provider(self) -> None:
        """命中启用登记且有提供者才返回实例。"""
        provider = _Provider()

        assert _outlet(provider=provider).provider_for("role") is provider
        assert _outlet(status="disabled", provider=provider).provider_for("role") is None
        assert _outlet(provider=None).provider_for("role") is None
        assert _outlet(provider=provider).provider_for("unknown") is None

    async def test_registry_is_exposed(self) -> None:
        """登记注册表可取出（供登记核对）。"""
        outlet = _outlet(provider=_Provider())

        assert [record.data_source_key for record in outlet.registry.catalog_records()] == ["role"]

    async def test_empty_provider_returns_no_rows(self) -> None:
        """占位提供者恒空行。"""
        provider = EmptyDictDataSource("placeholder")

        assert provider.data_source == "placeholder"
        assert list(await provider.load("role", DEFAULT_LOCALE)) == []


class TestRoutedRead(UnitCase):
    """出口取数：版本一致 / 缓存命中 / 过滤 / 截断 / 失败兜底。"""

    async def setup_layer(self) -> None:
        """准备四条条目的提供者与出口。"""
        await super().setup_layer()
        self.provider = _Provider(
            items=ConcurrentStableList(
                (_item(1, "甲"), _item(2, "乙", parent=1), _item(3, "丙", parent=1), _item(4, "丁"))
            )
        )
        self.cache = MemoryDictCacheRegion()
        self.source = RoutedDataSource(
            _outlet(provider=self.provider),
            cache=self.cache,
            options=DictOptions(lock_wait_seconds=0.0),
        )

    async def test_unregistered_returns_empty_result(self) -> None:
        """未登记标识返回版本 0、`items=()`。"""
        source = RoutedDataSource(_outlet(provider=None), cache=self.cache)

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert (result.version, result.total) == (0, 0)
        assert list(result.items or ()) == []

    async def test_same_version_returns_none_items(self) -> None:
        """客户端版本与缓存版本一致时 `items=None`（不读库）。"""
        result = await self.source.by_type(DictQuery(data_source_key="role", version=0))

        assert result.items is None
        assert list(self.provider.calls) == []

    async def test_second_read_hits_cache(self) -> None:
        """首次回源并写缓存；第二次同版本直接命中缓存不再回源。"""
        first = await self.source.by_type(DictQuery(data_source_key="role"))
        second = await self.source.by_type(DictQuery(data_source_key="role"))

        assert first.items is not None
        assert [item.value for item in first.items] == ["v1", "v2", "v3", "v4"]
        assert second.items is not None
        assert [item.value for item in second.items] == ["v1", "v2", "v3", "v4"]
        assert len(self.provider.calls) == 1
        assert self.provider.calls[0] == ("role", DEFAULT_LOCALE)

    async def test_filters_do_not_touch_cache(self) -> None:
        """带过滤条件的读不进缓存（整类型快照不被污染）。"""
        filtered = await self.source.by_type(DictQuery(data_source_key="role", keyword="丙"))

        assert [item.id for item in filtered.items or ()] == [3]
        key = self.cache.type_cache_key(None, DEFAULT_LOCALE, "role")
        assert self.cache.get(key) is None

    async def test_keyword_matches_label_value_and_code(self) -> None:
        """关键字命中 label / value / code 任一处。"""
        by_label = await self.source.by_type(DictQuery(data_source_key="role", keyword="乙"))
        by_value = await self.source.by_type(DictQuery(data_source_key="role", keyword="v4"))
        by_code = await self.source.by_type(DictQuery(data_source_key="role", keyword="c1"))

        assert [item.id for item in by_label.items or ()] == [2]
        assert [item.id for item in by_value.items or ()] == [4]
        assert [item.id for item in by_code.items or ()] == [1]

    async def test_parent_zero_means_top_level(self) -> None:
        """`parent_id=0` 取顶层，正数取该父级下条目。"""
        top = await self.source.by_type(DictQuery(data_source_key="role", parent_id=0))
        children = await self.source.by_type(DictQuery(data_source_key="role", parent_id=1))

        assert [item.id for item in top.items or ()] == [1, 4]
        assert [item.id for item in children.items or ()] == [2, 3]

    async def test_ids_subset(self) -> None:
        """按条目 id 子集取（顺序按提供者返回序）。"""
        result = await self.source.by_type(DictQuery(data_source_key="role", ids=ConcurrentStableList((4, 2))))

        assert [item.id for item in result.items or ()] == [2, 4]

    async def test_limit_truncates_and_flags_more(self) -> None:
        """超过上限即截断并置 `has_more`，总数仍为命中数。"""
        result = await self.source.by_type(DictQuery(data_source_key="role", limit=2))

        assert [item.id for item in result.items or ()] == [1, 2]
        assert (result.has_more, result.total) == (True, 4)

    async def test_limit_shares_full_type_cache(self) -> None:
        """带 limit 的探针读共享整类型全量缓存：首次回源存全量，后续 limit / 全量读均命中缓存。"""
        limited = await self.source.by_type(DictQuery(data_source_key="role", limit=2))
        again = await self.source.by_type(DictQuery(data_source_key="role", limit=2))
        full = await self.source.by_type(DictQuery(data_source_key="role"))

        assert [item.id for item in limited.items or ()] == [1, 2]
        assert (limited.has_more, limited.total) == (True, 4)
        assert [item.id for item in again.items or ()] == [1, 2]
        assert [item.id for item in full.items or ()] == [1, 2, 3, 4]
        assert (full.has_more, full.total) == (False, 4)
        assert len(self.provider.calls) == 1

    async def test_provider_failure_degrades_without_caching(self) -> None:
        """提供者抛错 → 空结果，且失败结果不写缓存。"""
        source = RoutedDataSource(
            _outlet(provider=_Provider(raises=True)),
            cache=self.cache,
            options=DictOptions(lock_wait_seconds=0.0),
        )

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert list(result.items or ()) == []
        assert self.cache.get(self.cache.type_cache_key(None, DEFAULT_LOCALE, "role")) is None

    async def test_lock_contention_rereads_cache(self) -> None:
        """未获锁时短暂等待再读缓存，命中即返回（防击穿的主路径）。"""
        cache = _WaitedCacheRegion()
        source = RoutedDataSource(
            _outlet(provider=self.provider),
            cache=cache,
            options=DictOptions(lock_wait_seconds=0.0),
        )

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert result.items is not None
        assert [item.id for item in result.items] == [1]
        assert list(self.provider.calls) == []

    async def test_batch_probe_limit_shares_type_cache(self) -> None:
        """批量合并的探针截断（limit=probe_limit）命中整类型缓存，不逐请求回源。"""
        first = await self.source.batch(DictBatchQuery(types=ConcurrentStableList(("role",))))
        second = await self.source.batch(DictBatchQuery(types=ConcurrentStableList(("role",))))

        assert [item.id for item in first.items["role"].items or ()] == [1, 2, 3, 4]
        assert [item.id for item in second.items["role"].items or ()] == [1, 2, 3, 4]
        assert len(self.provider.calls) == 1

    async def test_batch_uses_request_locale_and_context(self) -> None:
        """批量取数：入参语言非缺省时以入参为准，缺省时沿用上下文语言。"""
        batch = await self.source.batch(DictBatchQuery(types=ConcurrentStableList(("role", "post")), locale="en-US"))

        assert [call[1] for call in self.provider.calls] == ["en-US"]
        assert set(batch.items) == {"role", "post"}
        assert list(batch.items["post"].items or ()) == []
        assert batch.version == 0

    async def test_batch_falls_back_to_context_locale(self) -> None:
        """入参语言为缺省值时用请求上下文语言。"""
        token = current_dict_locale.set("en-US")
        try:
            await self.source.batch(DictBatchQuery(types=ConcurrentStableList(("role",))))
        finally:
            current_dict_locale.reset(token)

        assert self.provider.calls[0] == ("role", "en-US")

    async def test_stale_snapshot_triggers_reload(self) -> None:
        """缓存载荷版本与当前版本不符即视为未命中并回源。"""
        await self.cache.aset_type(
            None, DEFAULT_LOCALE, "role", {"version": 0, "items": [], "has_more": False, "total": 0}, 60
        )
        self.cache.bump_version(None)

        result = await self.source.by_type(DictQuery(data_source_key="role"))

        assert result.version == 1
        assert [item.id for item in result.items or ()] == [1, 2, 3, 4]

    async def test_snapshot_with_illegal_items_layer(self) -> None:
        """载荷 `items` 非列表时按空条目集返回（脏载荷不当成命中数据）。"""
        await self.cache.aset_type(
            None, DEFAULT_LOCALE, "role", {"version": 0, "items": "bad", "has_more": False, "total": 9}, 60
        )

        result = await self.source.by_type(DictQuery(data_source_key="role"))

        assert list(result.items or ()) == []
        assert result.total == 9

    async def test_lock_contention_with_filter_skips_cache_reread(self) -> None:
        """未获锁且带过滤条件时不重读缓存（直接回源）。"""
        cache = _WaitedCacheRegion()
        source = RoutedDataSource(
            _outlet(provider=self.provider),
            cache=cache,
            options=DictOptions(lock_wait_seconds=0.0),
        )

        result = await source.by_type(DictQuery(data_source_key="role", keyword="甲"))

        assert [item.id for item in result.items or ()] == [1]
        assert cache.reads == 0

    async def test_lock_contention_with_cache_miss_reloads(self) -> None:
        """未获锁且缓存仍未命中时继续回源（不让请求空转）。"""
        cache = _NeverCachedRegion()
        source = RoutedDataSource(
            _outlet(provider=self.provider),
            cache=cache,
            options=DictOptions(lock_wait_seconds=0.0),
        )

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert [item.id for item in result.items or ()] == [1, 2, 3, 4]
        assert len(self.provider.calls) == 1

    async def test_cache_and_outlet_properties(self) -> None:
        """缓存域与出口可供核对（与写入方 / 取数共用同一实例）。"""
        assert self.source.cache is self.cache
        assert self.source.outlet.provider_for("role") is self.provider


class _WaitedCacheRegion(MemoryDictCacheRegion):
    """首读未命中、等锁后再读命中的缓存域（覆盖击穿防抖的等待分支）。"""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    async def alock(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        token: str,
        ttl: int = 5,
    ) -> bool:
        """恒不获锁（模拟他进程正在回源）。"""
        del tenant, locale, data_source_key, token, ttl
        return False

    async def aget_type(self, tenant: str | None, locale: str, data_source_key: str) -> object | None:
        """首次未命中，其后返回版本一致的快照。"""
        del tenant, locale, data_source_key
        self.reads += 1
        if self.reads == 1:
            return None
        snapshot = DictItem(id=1, value="v1", label="甲", code="c1", sort=1)
        return {"version": 0, "items": [snapshot.model_dump(mode="json")], "has_more": False, "total": 1}


class _NeverCachedRegion(MemoryDictCacheRegion):
    """恒不获锁且缓存恒未命中的缓存域（覆盖等待后仍空的分支）。"""

    async def alock(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        token: str,
        ttl: int = 5,
    ) -> bool:
        """恒不获锁。"""
        del tenant, locale, data_source_key, token, ttl
        return False

    async def aget_type(self, tenant: str | None, locale: str, data_source_key: str) -> object | None:
        """恒未命中。"""
        del tenant, locale, data_source_key
        return None


class _WaitedSubsetCacheRegion(MemoryDictCacheRegion):
    """翻译子集缓存：首读未命中、等锁后重读命中（覆盖回源互斥等待分支）。"""

    def __init__(self) -> None:
        super().__init__()
        self.subset_reads = 0

    async def alock(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        token: str,
        ttl: int = 5,
    ) -> bool:
        """恒不获锁（模拟他进程正在回源）。"""
        del tenant, locale, data_source_key, token, ttl
        return False

    async def aid_subset(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        ids: ConcurrentStableList[int],
    ) -> ConcurrentStableDict[int, str]:
        """首次返回空，其后返回已回填的子集。"""
        del tenant, locale, data_source_key, ids
        self.subset_reads += 1
        if self.subset_reads == 1:
            return ConcurrentStableDict()
        return ConcurrentStableDict({1: "甲"})


class _NeverSubsetCacheRegion(MemoryDictCacheRegion):
    """翻译子集缓存：恒不获锁且子集恒未命中（覆盖等待后仍回源分支）。"""

    async def alock(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        token: str,
        ttl: int = 5,
    ) -> bool:
        """恒不获锁。"""
        del tenant, locale, data_source_key, token, ttl
        return False

    async def aid_subset(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        ids: ConcurrentStableList[int],
    ) -> ConcurrentStableDict[int, str]:
        """恒未命中。"""
        del tenant, locale, data_source_key, ids
        return ConcurrentStableDict()


class _LateLockSubsetCacheRegion(_NeverSubsetCacheRegion):
    """翻译子集缓存：首次未获锁、等待重试获锁（覆盖重试获锁分支）。"""

    def __init__(self) -> None:
        super().__init__()
        self.lock_calls = 0

    async def alock(
        self,
        tenant: str | None,
        locale: str,
        data_source_key: str,
        token: str,
        ttl: int = 5,
    ) -> bool:
        """首次未获锁，其后获锁。"""
        del tenant, locale, data_source_key, token, ttl
        self.lock_calls += 1
        return self.lock_calls > 1


class TestRoutedTranslate(UnitCase):
    """出口翻译：按条目 id 子集回源、缓存复用与降级。"""

    async def setup_layer(self) -> None:
        """准备翻译入口（与取数共用缓存域）。"""
        await super().setup_layer()
        self.provider = _Provider(items=ConcurrentStableList((_item(1, "甲"), _item(2, "乙"), _item(3, "丙"))))
        self.cache = MemoryDictCacheRegion()
        self.translator = RoutedDictTranslator(_outlet(provider=self.provider), cache=self.cache)

    async def test_translates_only_missing_ids(self) -> None:
        """首次全量回源并回填子集缓存；第二次只回源缺失 id。"""
        first = await self.translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )
        second = await self.translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2, 3)))
        )

        assert dict(first) == {1: "甲", 2: "乙"}
        assert dict(second) == {1: "甲", 2: "乙", 3: "丙"}
        assert len(self.provider.calls) == 2

    async def test_all_cached_skips_provider(self) -> None:
        """全部命中子集缓存时不再回源。"""
        await self.translator.translate(DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,))))
        self.provider.calls.clear()

        translated = await self.translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(translated) == {1: "甲"}
        assert list(self.provider.calls) == []

    async def test_unregistered_and_empty_ids_return_empty(self) -> None:
        """未登记标识与空 id 序列都返回空映射。"""
        empty = RoutedDictTranslator(_outlet(provider=None), cache=self.cache)

        unregistered = await empty.translate(DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,))))
        no_ids = await self.translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList(()))
        )

        assert dict(unregistered) == {}
        assert dict(no_ids) == {}

    async def test_source_rows_without_requested_ids_return_empty(self) -> None:
        """回源行里没有请求的 id 时返回空映射（不回填无关子集）。"""
        translator = RoutedDictTranslator(
            _outlet(provider=_Provider(items=ConcurrentStableList((_item(9, "外"),)))), cache=self.cache
        )

        translated = await translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(translated) == {}

    async def test_lock_contention_rereads_subset_cache(self) -> None:
        """未获翻译互斥锁等待后重读子集命中即返回（不回源）。"""
        cache = _WaitedSubsetCacheRegion()
        translator = RoutedDictTranslator(
            _outlet(provider=self.provider), cache=cache, options=DictOptions(lock_wait_seconds=0.0)
        )

        translated = await translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(translated) == {1: "甲"}
        assert list(self.provider.calls) == []

    async def test_lock_contention_with_subset_miss_reloads(self) -> None:
        """未获翻译互斥锁且重读仍未命中时继续回源（不让请求空转）。"""
        translator = RoutedDictTranslator(
            _outlet(provider=self.provider),
            cache=_NeverSubsetCacheRegion(),
            options=DictOptions(lock_wait_seconds=0.0),
        )

        translated = await translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )

        assert dict(translated) == {1: "甲", 2: "乙"}
        assert len(self.provider.calls) == 1

    async def test_lock_contention_retry_acquires_lock(self) -> None:
        """未获锁等待重读仍缺且重试获锁时按获锁路径回源并释放锁。"""
        cache = _LateLockSubsetCacheRegion()
        translator = RoutedDictTranslator(
            _outlet(provider=self.provider), cache=cache, options=DictOptions(lock_wait_seconds=0.0)
        )

        translated = await translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(translated) == {1: "甲"}
        assert cache.lock_calls == 2
        assert len(self.provider.calls) == 1

    async def test_provider_failure_returns_cached_only(self) -> None:
        """回源失败只回已缓存部分（不给调用方抛错）。"""
        translator = RoutedDictTranslator(_outlet(provider=_Provider(raises=True)), cache=self.cache)
        await self.cache.aset_id_subset(None, DEFAULT_LOCALE, "role", ConcurrentStableDict({1: "甲"}))

        translated = await translator.translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )

        assert dict(translated) == {1: "甲"}


class TestProviderRegistry(UnitCase):
    """平台内建提供者注册表：登记覆盖写、清理后不残留。"""

    async def cleanup_layer(self) -> None:
        """删除本用例登记的提供者（不动既有登记）。"""
        providers = outlet_module._PROVIDERS  # pyright: ignore[reportPrivateUsage]
        if "ds-ut" in providers:
            providers.delete("ds-ut")
        await super().cleanup_layer()

    async def test_register_and_list(self) -> None:
        """登记后可在副本中查到（同一标识覆盖写，不重复）。"""
        register_data_source(_Provider(data_source="ds-ut"))

        registered = registered_data_sources()

        assert "ds-ut" in registered
        assert registered["ds-ut"].data_source == "ds-ut"

    async def test_build_outlet_from_catalog(self) -> None:
        """按构建期清单构造出口：清单非空，未登记标识解析为空。"""
        outlet = build_data_source_outlet()

        assert len(outlet.registry.catalog_records()) > 0
        assert outlet.provider_for("no_such_data_source") is None
