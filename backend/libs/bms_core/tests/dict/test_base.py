"""字典取数 / 翻译 / 缓存域三契约（Kiwi 2767）：运行参数、契约缺省、缓存键与版本接口。

为什么钉住：`items=None` 是「版本一致、前端复用本地缓存」的唯一信号，与「确无数据」用 `()` 区分；
把两者混同会让前端要么永久显示空字典、要么每次全量拉取。缓存键带语言与条目标识、锁键前缀必须落在
`bms:{租户|域}:` 之后（旧实现拼成 `lock:bms:...`，多环境共用 Redis 时无法按前缀清库）。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportReturnType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.dict import base as base_module
from bms_core.dict.base import (
    DICT_CACHE_DOMAIN,
    DICT_PROBE_LIMIT,
    DICT_STATUSES,
    NULL_DICT_VERSION,
    BaseDataSource,
    BaseDictTranslator,
    DictBatchQuery,
    DictBatchResult,
    DictCacheRegion,
    DictItem,
    DictOptions,
    DictQuery,
    DictTranslateQuery,
    DictTypeResult,
    current_dict_locale,
    get_data_source,
    get_dict_cache_region,
    get_dict_translator,
)
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2767)


class _Source(BaseDataSource):
    """最小取数实现（只用于验证契约可达）。"""

    auto_register = False

    async def by_type(self, query: DictQuery) -> DictTypeResult:
        """回空条目集。"""
        return DictTypeResult(version=1, items=ConcurrentStableList(()))

    async def batch(self, query: DictBatchQuery) -> DictBatchResult:
        """回空映射。"""
        return DictBatchResult(version=1, items=ConcurrentStableDict())


class _Translator(BaseDictTranslator):
    """最小翻译实现。"""

    auto_register = False

    async def translate(self, query: DictTranslateQuery) -> ConcurrentStableDict[int, str]:
        """原样回 id 文本。"""
        return ConcurrentStableDict({item_id: str(item_id) for item_id in query.ids})


class _Region(DictCacheRegion):
    """不覆写异步接口的缓存域（覆盖基类缺省实现）。"""

    auto_register = False

    def __init__(self) -> None:
        self.data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.version = 0

    def get(self, key: str) -> object | None:
        """读内存表。"""
        return self.data.get(key)

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """写内存表。"""
        del ttl
        self.data.set(key, value)

    def delete(self, key: str) -> bool:
        """删内存表。"""
        return self.data.delete(key)

    def get_global_version(self) -> int:
        """取版本号。"""
        return self.version


def _request() -> Any:
    """构造带装配配置的请求对象。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestOptions(UnitCase):
    """出口运行参数（唯一来源 `[dict]` 配置节）。"""

    def test_defaults_match_probe_limit(self) -> None:
        """缺省探针上限与模块常量一致（阈值 2000 + 1）。"""
        options = DictOptions()

        assert options.probe_limit == DICT_PROBE_LIMIT == 2001

    def test_from_settings_reads_dict_section(self) -> None:
        """从配置节构造，逐项取配置值。"""
        settings = Settings.model_validate(
            {"dict": {"type_ttl_seconds": 11, "empty_ttl_seconds": 2, "lock_ttl_seconds": 3, "lock_wait_seconds": 0.5}}
        )

        options = DictOptions.from_settings(settings)

        assert (options.type_ttl_seconds, options.empty_ttl_seconds) == (11, 2)
        assert (options.lock_ttl_seconds, options.lock_wait_seconds) == (3, 0.5)


class TestContracts(UnitCase):
    """参数对象与结果契约。"""

    def test_query_defaults(self) -> None:
        """单类型取数缺省：无版本 / 关键字 / 父级 / id 子集 / 上限。"""
        query = DictQuery(data_source_key="role")

        assert (query.version, query.keyword, query.parent_id, query.ids, query.limit) == (
            None,
            None,
            None,
            None,
            None,
        )

    def test_batch_and_translate_defaults(self) -> None:
        """批量与翻译参数默认语言为 `zh-CN`。"""
        assert DictBatchQuery(types=ConcurrentStableList(("role",))).locale == DEFAULT_LOCALE
        assert DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,))).locale == DEFAULT_LOCALE

    def test_item_and_result_defaults(self) -> None:
        """条目缺省值与非空条目集三态。"""
        item = DictItem(value="v", label="标签")

        assert (item.id, item.code, item.parent_id, item.sort, item.status, item.color) == (
            0,
            "",
            None,
            0,
            "enabled",
            None,
        )
        assert DictTypeResult().items is None
        assert list(DictBatchResult().items) == []
        assert (NULL_DICT_VERSION, DICT_PROBE_LIMIT) == (1, 2001)

    def test_statuses_and_locale_context(self) -> None:
        """条目状态取值与请求语言上下文缺省。"""
        assert list(DICT_STATUSES) == ["enabled", "disabled"]
        assert current_dict_locale.get() == DEFAULT_LOCALE

    async def test_minimal_implementations_are_usable(self) -> None:
        """契约实现可直调（分别验证取数与翻译可达）。"""
        translated = await _Translator().translate(
            DictTranslateQuery(data_source_key="r", ids=ConcurrentStableList((7,)))
        )
        assert dict(translated) == {7: "7"}
        assert (await _Source().by_type(DictQuery(data_source_key="r"))).items is not None


class TestCacheRegion(UnitCase):
    """缓存域键与版本 / 锁接口缺省实现。"""

    async def test_domain_and_keys(self) -> None:
        """域固定 `dict`；类型键带语言、锁键在域之后、子集键带 `id` 后缀。"""
        region = _Region()

        assert region.domain == DICT_CACHE_DOMAIN == "dict"
        assert region.type_cache_key("t1", "zh-CN", "role") == "bms:t1:dict:zh-CN:role"
        assert region.id_cache_key("t1", "zh-CN", "role") == "bms:t1:dict:zh-CN:role:id"
        assert region.lock_cache_key("t1", "zh-CN", "role") == "bms:t1:dict:lock:zh-CN:role"
        assert region.version_cache_key(None) == "bms:global:dict:version"

    async def test_type_cache_roundtrip(self) -> None:
        """类型键读写删代理同步实现。"""
        region = _Region()

        await region.aset_type(None, "zh-CN", "role", {"items": []}, 30)
        assert await region.aget_type(None, "zh-CN", "role") == {"items": []}
        await region.adrop_type(None, "zh-CN", "role")
        assert await region.aget_type(None, "zh-CN", "role") is None

    async def test_id_subset_reads_only_requested_ids(self) -> None:
        """子集读按 `str(id)` 精确匹配，未命中即跳过；载荷非映射按未命中。"""
        region = _Region()
        assert dict(await region.aid_subset(None, "zh-CN", "role", ConcurrentStableList((1,)))) == {}

        await region.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({1: "甲", 2: "乙"}))
        assert dict(await region.aid_subset(None, "zh-CN", "role", ConcurrentStableList((2, 3)))) == {2: "乙"}

        region.set(region.id_cache_key(None, "zh-CN", "role"), "not-a-mapping")
        assert dict(await region.aid_subset(None, "zh-CN", "role", ConcurrentStableList((2,)))) == {}

    async def test_id_subset_write_merges_existing(self) -> None:
        """子集回填与既有映射合并后整体写入，删除后清空。"""
        region = _Region()
        await region.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({1: "甲"}))

        await region.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({2: "乙"}))

        cached = region.get(region.id_cache_key(None, "zh-CN", "role"))
        assert cached == {"1": "甲", "2": "乙"}
        await region.adrop_id_subset(None, "zh-CN", "role")
        assert region.get(region.id_cache_key(None, "zh-CN", "role")) is None

    async def test_version_and_lock_defaults(self) -> None:
        """版本读走全局版本号、递增缺省 +1；缺省锁恒获锁恒释放。"""
        region = _Region()
        region.version = 4

        assert await region.aversion(None) == 4
        assert await region.aincrease_version(None) == 5
        assert region.is_version_current(4, tenant=None) is True
        assert await region.alock(None, "zh-CN", "role", "tok") is True
        assert await region.arelease_lock(None, "zh-CN", "role", "tok") is True


class TestProviders(UnitCase):
    """依赖注入提供者。"""

    def test_three_providers_resolve_with_contract_version(self) -> None:
        """三个提供者按配置解析并校验各自契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_data_source(_request()) is cast("Any", sentinel)
        assert get_dict_translator(_request()) is cast("Any", sentinel)
        assert get_dict_cache_region(_request()) is cast("Any", sentinel)
        assert list(calls) == [
            ("data_source", settings.data_source.provider, BaseDataSource.contract_version),
            ("dict_translator", settings.dict_translator.provider, BaseDictTranslator.contract_version),
            ("dict_cache_region", settings.dict_cache_region.provider, DictCacheRegion.contract_version),
        ]
