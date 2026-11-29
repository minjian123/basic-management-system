"""国际化缓存域两层与版本化载荷（Kiwi 2910）。

为什么钉住：语言包与语言清单都靠**版本化载荷**做「改完即生效」，四处错了会静默给出旧文案：
① 载荷里的版本与当前版本不符必须按**未命中**处理（不能把旧值当命中返回）；
② 载荷结构非法（缺段 / 类型不符）一律按未命中——脏缓存不得冲进业务栈；
③ Redis 实现必须先 L1 后共享层，共享层命中要回填 L1；删除要两层都删（`或` 关系）；
④ 版本号脏值 / 缺失按 0（计数器回退不能让所有实例永久判未命中）。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportAttributeAccessIssue=false
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportCallIssue=false, reportUnusedCoroutine=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest

from bms_core.cache.redis import RedisCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.i18n import cache as cache_module
from bms_core.i18n.cache import (
    DEFAULT_MAX_ITEMS,
    I18N_CACHE_DOMAIN,
    PAYLOAD_LOCALES,
    PAYLOAD_MESSAGES,
    PAYLOAD_VERSION,
    I18nCacheRegion,
    MemoryI18nCacheRegion,
    RedisI18nCacheRegion,
    build_locales_payload,
    build_messages_payload,
    get_i18n_cache_region,
    read_locales_payload,
    read_messages_payload,
)
from bms_core.i18n.locale import LocaleInfo
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2910)

_MESSAGES: ConcurrentStableDict[str, str] = ConcurrentStableDict({"common.confirm": "确定", "common.cancel": "取消"})
"""用例语言包（两键）。"""

_LOCALES: ConcurrentStableList[LocaleInfo] = ConcurrentStableList(
    (
        LocaleInfo(code="zh-CN", name="简体中文", is_default=True, sort=0),
        LocaleInfo(code="en-US", name="English", sort=10),
    )
)
"""用例语言清单（两语言）。"""


class _SyncOnlyRegion(I18nCacheRegion):
    """只实现同步契约的子类：用于驱动异步方法的未实现兜底。

    `auto_register = False`：业务侧替身，不进插件注册表。
    """

    auto_register = False

    def get(self, key: str) -> object | None:
        """读缓存（恒未命中）。"""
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


class TestMessagesPayload(UnitCase):
    """语言包载荷：构造与读取（版本 / 结构校验）。"""

    def test_round_trip(self) -> None:
        """构造后按同版本读回同样映射。"""
        payload = build_messages_payload(3, _MESSAGES)

        read = read_messages_payload(payload, 3)

        assert read is not None
        assert dict(read) == dict(_MESSAGES)
        assert payload == {PAYLOAD_VERSION: 3, PAYLOAD_MESSAGES: dict(_MESSAGES)}

    def test_version_mismatch_is_miss(self) -> None:
        """版本不符按未命中（旧载荷不得当命中）。"""
        assert read_messages_payload(build_messages_payload(1, _MESSAGES), 2) is None

    def test_non_mapping_is_miss(self) -> None:
        """非对象载荷按未命中。"""
        assert read_messages_payload([1, 2], 0) is None
        assert read_messages_payload("x", 0) is None

    def test_body_not_mapping_is_miss(self) -> None:
        """语言包段不是对象按未命中。"""
        assert read_messages_payload({PAYLOAD_VERSION: 0, PAYLOAD_MESSAGES: ["a"]}, 0) is None

    def test_values_coerced_to_text(self) -> None:
        """键值统一转字符串（Redis JSON 往返后类型可能漂移）。"""
        read = read_messages_payload({PAYLOAD_VERSION: 0, PAYLOAD_MESSAGES: {1: 2}}, 0)

        assert read is not None
        assert dict(read) == {"1": "2"}


class TestLocalesPayload(UnitCase):
    """语言清单载荷：构造与读取（逐字段校验）。"""

    def test_round_trip(self) -> None:
        """构造后按同版本读回同样条目。"""
        read = read_locales_payload(build_locales_payload(2, _LOCALES), 2)

        assert read is not None
        assert [(item.code, item.name, item.rtl, item.is_default, item.status, item.sort) for item in read] == [
            ("zh-CN", "简体中文", False, True, "enabled", 0),
            ("en-US", "English", False, False, "enabled", 10),
        ]

    def test_version_mismatch_is_miss(self) -> None:
        """版本不符按未命中。"""
        assert read_locales_payload(build_locales_payload(1, _LOCALES), 2) is None

    def test_non_mapping_is_miss(self) -> None:
        """非对象载荷按未命中。"""
        assert read_locales_payload(None, 0) is None

    def test_body_not_iterable_is_miss(self) -> None:
        """清单段不是可迭代按未命中。"""
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: 1}, 0) is None

    def test_body_text_is_miss(self) -> None:
        """清单段是字符串按未命中（字符串可迭代但不是清单）。"""
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: "zh-CN"}, 0) is None

    def test_row_not_mapping_is_miss(self) -> None:
        """清单条目不是对象按未命中。"""
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: ["zh-CN"]}, 0) is None

    def test_missing_code_is_miss(self) -> None:
        """条目缺 code / code 为空按未命中。"""
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: [{"name": "x"}]}, 0) is None
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: [{"code": ""}]}, 0) is None
        assert read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: [{"code": 1}]}, 0) is None

    def test_optional_fields_defaulted(self) -> None:
        """缺省字段补默认值（名称空串 / 非 RTL / 启用 / 排序 0）。"""
        read = read_locales_payload({PAYLOAD_VERSION: 0, PAYLOAD_LOCALES: [{"code": "zh-CN"}]}, 0)

        assert read is not None
        assert (read[0].name, read[0].rtl, read[0].is_default, read[0].status, read[0].sort) == (
            "",
            False,
            False,
            "enabled",
            0,
        )


class TestCacheKeys(UnitCase):
    """缓存键构成：域固定 `i18n`，租户位与业务键按规范拼。"""

    def test_domain_is_fixed(self) -> None:
        """域简称固定（键第二段之后的域位）。"""
        assert MemoryI18nCacheRegion().domain == I18N_CACHE_DOMAIN
        assert DEFAULT_MAX_ITEMS == 64

    def test_key_shapes(self) -> None:
        """全局与租户位两种键形态。"""
        region = MemoryI18nCacheRegion()

        assert region.messages_cache_key(None, "zh-CN") == "bms:global:i18n:messages:zh-CN"
        assert region.locales_cache_key(None) == "bms:global:i18n:locales"
        assert region.version_cache_key(None) == "bms:global:i18n:version"
        assert region.messages_cache_key("7", "en-US") == "bms:7:i18n:messages:en-US"
        assert region.locales_cache_key("7") == "bms:7:i18n:locales"
        assert region.version_cache_key("7") == "bms:7:i18n:version"


class TestMemoryRegion(UnitCase):
    """进程内实现：L1 + 按租户版本。"""

    async def test_sync_contract_delegates_l1(self) -> None:
        """同步读写删代理 L1。"""
        region = MemoryI18nCacheRegion()

        region.set("k", {"v": 1}, 60)

        assert region.get("k") == {"v": 1}
        assert region.delete("k") is True
        assert region.delete("k") is False
        assert region.get("k") is None

    async def test_messages_round_trip_and_drop(self) -> None:
        """语言包写入后同版本可读，删除后未命中。"""
        region = MemoryI18nCacheRegion()

        await region.aset_messages(None, "zh-CN", _MESSAGES, version=0, ttl=60)
        cached = await region.aget_messages(None, "zh-CN", version=0)
        await region.adrop_messages(None, "zh-CN")

        assert cached is not None
        assert dict(cached) == dict(_MESSAGES)
        assert await region.aget_messages(None, "zh-CN", version=0) is None

    async def test_messages_version_mismatch_is_miss(self) -> None:
        """版本变化后旧载荷未命中。"""
        region = MemoryI18nCacheRegion()

        await region.aset_messages(None, "zh-CN", _MESSAGES, version=1, ttl=60)

        assert await region.aget_messages(None, "zh-CN", version=2) is None

    async def test_locales_round_trip_and_drop(self) -> None:
        """语言清单写入后同版本可读，删除后未命中。"""
        region = MemoryI18nCacheRegion()

        await region.aset_locales(None, _LOCALES, version=0, ttl=60)
        cached = await region.aget_locales(None, version=0)
        await region.adrop_locales(None)

        assert cached is not None
        assert [item.code for item in cached] == ["zh-CN", "en-US"]
        assert await region.aget_locales(None, version=0) is None

    async def test_version_counter_per_tenant(self) -> None:
        """版本按租户独立计数，全局号取求和。"""
        region = MemoryI18nCacheRegion()

        assert await region.aversion(None) == 0
        assert await region.aincrease_version(None) == 1
        assert await region.aincrease_version(None) == 2
        assert await region.aincrease_version("7") == 1
        assert await region.aversion("7") == 1
        assert region.get_global_version() == 3


class _RedisRegionCase(UnitCase):
    """公共前置：fakeredis 承载共享层（CI 无外部 Redis）。"""

    async def setup_layer(self) -> None:
        """建假客户端与两层实现（同步 / 异步共享同一假服务端，与真实 Redis 一致）。"""
        await super().setup_layer()
        self.server = fakeredis.FakeServer()
        self.sync = fakeredis.FakeRedis(server=self.server, decode_responses=True)
        self.async_redis = fakeredis.aioredis.FakeRedis(server=self.server, decode_responses=True)
        self.redis_region = RedisCacheRegion(sync_client=self.sync, async_client=self.async_redis)
        self.region = RedisI18nCacheRegion(redis_region=self.redis_region)

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        self.sync.flushall()
        await self.async_redis.flushall()
        self.sync.close()
        await self.async_redis.aclose()
        await super().cleanup_layer()


class TestRedisRegionSync(_RedisRegionCase):
    """Redis 实现同步面：L1 优先、共享层回填、删除取或。"""

    def test_set_writes_both_layers(self) -> None:
        """写入同时落 L1 与共享层。"""
        self.region.set("k", {"v": 1})

        assert self.region._l1.get("k") == {"v": 1}
        assert self.redis_region.get("k") == {"v": 1}

    def test_get_prefers_l1(self) -> None:
        """L1 命中直接返回（不再访问共享层）。"""
        self.region.set("k", {"v": 1})

        assert self.region.get("k") == {"v": 1}

    def test_get_fills_l1_from_shared_layer(self) -> None:
        """共享层命中回填 L1。"""
        self.redis_region.set("k", {"v": 2})

        assert self.region.get("k") == {"v": 2}
        assert self.region._l1.get("k") == {"v": 2}

    def test_get_miss_returns_none(self) -> None:
        """两层都未命中返回 None。"""
        assert self.region.get("absent") is None

    def test_delete_covers_both_layers(self) -> None:
        """任一层删到即算删到（L1 有 / 共享层有 / 都没有三种）。"""
        self.region.set("both", {"v": 1})
        self.redis_region.set("shared", {"v": 1})

        assert self.region.delete("both") is True
        assert self.region.delete("shared") is True
        assert self.region.delete("absent") is False
        assert self.redis_region.get("both") is None

    def test_global_version_from_shared_layer(self) -> None:
        """全局版本号取共享层（跨实例可见）。"""
        assert self.region.get_global_version() == self.redis_region.get_global_version()

    async def test_setup_and_close_delegate(self) -> None:
        """生命周期钩子委托共享层（幂等）。"""
        await self.region.setup()
        await self.region.aclose()

    def test_exposes_redis_region(self) -> None:
        """暴露共享层供写路径 DEL / INCR 使用。"""
        assert self.region.redis_region is self.redis_region


class TestRedisRegionMessages(_RedisRegionCase):
    """Redis 实现语言包层：L1 → 共享层 → 回填。"""

    async def test_write_read_round_trip(self) -> None:
        """写入后两层均有载荷，同版本可读。"""
        await self.region.aset_messages(None, "zh-CN", _MESSAGES, version=0, ttl=60)

        cached = await self.region.aget_messages(None, "zh-CN", version=0)

        assert cached is not None
        assert dict(cached) == dict(_MESSAGES)
        assert self.redis_region.get(self.region.messages_cache_key(None, "zh-CN")) is not None

    async def test_l1_hit(self) -> None:
        """L1 命中直接返回。"""
        await self.region.aset_messages(None, "zh-CN", _MESSAGES, version=0, ttl=60)

        cached = await self.region.aget_messages(None, "zh-CN", version=0)

        assert cached is not None
        assert dict(cached) == dict(_MESSAGES)

    async def test_shared_layer_hit_fills_l1(self) -> None:
        """共享层命中回填 L1（另一实例写入的载荷本实例可见）。"""
        key = self.region.messages_cache_key(None, "zh-CN")
        await self.redis_region.aset(key, build_messages_payload(0, _MESSAGES), 60)

        cached = await self.region.aget_messages(None, "zh-CN", version=0)

        assert cached is not None
        assert self.region._l1.get(key) is not None

    async def test_miss_returns_none(self) -> None:
        """两层未命中返回 None。"""
        assert await self.region.aget_messages(None, "zh-CN", version=0) is None

    async def test_version_mismatch_is_miss(self) -> None:
        """版本不符按未命中。"""
        await self.region.aset_messages(None, "zh-CN", _MESSAGES, version=1, ttl=60)

        assert await self.region.aget_messages(None, "zh-CN", version=2) is None

    async def test_drop_clears_both_layers(self) -> None:
        """删除同时清 L1 与共享层。"""
        key = self.region.messages_cache_key(None, "zh-CN")
        await self.region.aset_messages(None, "zh-CN", _MESSAGES, version=0, ttl=60)

        await self.region.adrop_messages(None, "zh-CN")

        assert self.region._l1.get(key) is None
        assert self.redis_region.get(key) is None


class TestRedisRegionLocales(_RedisRegionCase):
    """Redis 实现语言清单层：L1 → 共享层 → 回填。"""

    async def test_write_read_round_trip(self) -> None:
        """写入后同版本可读。"""
        await self.region.aset_locales(None, _LOCALES, version=0, ttl=60)

        cached = await self.region.aget_locales(None, version=0)

        assert cached is not None
        assert [item.code for item in cached] == ["zh-CN", "en-US"]

    async def test_l1_hit(self) -> None:
        """L1 命中直接返回。"""
        await self.region.aset_locales(None, _LOCALES, version=0, ttl=60)

        cached = await self.region.aget_locales(None, version=0)

        assert cached is not None
        assert len(cached) == 2

    async def test_shared_layer_hit_fills_l1(self) -> None:
        """共享层命中回填 L1。"""
        key = self.region.locales_cache_key(None)
        await self.redis_region.aset(key, build_locales_payload(0, _LOCALES), 60)

        cached = await self.region.aget_locales(None, version=0)

        assert cached is not None
        assert self.region._l1.get(key) is not None

    async def test_miss_returns_none(self) -> None:
        """两层未命中返回 None。"""
        assert await self.region.aget_locales(None, version=0) is None

    async def test_drop_clears_both_layers(self) -> None:
        """删除同时清 L1 与共享层。"""
        key = self.region.locales_cache_key(None)
        await self.region.aset_locales(None, _LOCALES, version=0, ttl=60)

        await self.region.adrop_locales(None)

        assert self.region._l1.get(key) is None
        assert self.redis_region.get(key) is None


class TestRedisRegionVersion(_RedisRegionCase):
    """Redis 实现版本号：缺失 / 脏值按 0，递增走共享层 INCR。"""

    async def test_missing_version_is_zero(self) -> None:
        """未初始化按 0。"""
        assert await self.region.aversion(None) == 0

    async def test_dirty_version_is_zero(self) -> None:
        """脏值（非整数）按 0。"""
        await self.redis_region.aset(self.region.version_cache_key(None), "not-a-number", 0)

        assert await self.region.aversion(None) == 0

    async def test_increase_uses_shared_counter(self) -> None:
        """递增走共享层，跨实例可见。"""
        assert await self.region.aincrease_version(None) == 1
        assert await self.region.aversion(None) == 1
        assert await self.region.aincrease_version(None) == 2


class TestAbstractContract(UnitCase):
    """抽象契约的未实现兜底（子类漏实现即立刻报错，不静默返回空）。"""

    async def test_message_methods_raise(self) -> None:
        """语言包层四个方法与两个版本方法未实现即抛错。"""
        region = _SyncOnlyRegion()

        with pytest.raises(NotImplementedError):
            await region.aget_messages(None, "zh-CN", version=0)
        with pytest.raises(NotImplementedError):
            await region.aset_messages(None, "zh-CN", _MESSAGES, version=0, ttl=60)
        with pytest.raises(NotImplementedError):
            await region.adrop_messages(None, "zh-CN")
        with pytest.raises(NotImplementedError):
            await region.aversion(None)
        with pytest.raises(NotImplementedError):
            await region.aincrease_version(None)

    async def test_locale_methods_raise(self) -> None:
        """语言清单层三个方法未实现即抛错。"""
        region = _SyncOnlyRegion()

        with pytest.raises(NotImplementedError):
            await region.aget_locales(None, version=0)
        with pytest.raises(NotImplementedError):
            await region.aset_locales(None, _LOCALES, version=0, ttl=60)
        with pytest.raises(NotImplementedError):
            await region.adrop_locales(None)


class TestGetCacheRegion(UnitCase):
    """依赖注入提供者：优先装配实例，否则按配置解析。"""

    def test_prefers_assembled_instance(self) -> None:
        """装配期登记的实例直接返回（与取数共用同一缓存域）。"""
        assembled = MemoryI18nCacheRegion()
        state = SimpleNamespace(settings=Settings(), i18n_cache_region=assembled)

        assert get_i18n_cache_region(SimpleNamespace(app=SimpleNamespace(state=state))) is assembled

    def test_resolves_from_config(self) -> None:
        """未装配时按配置解析（契约版本原样传出）。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        assembled = MemoryI18nCacheRegion()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return assembled

        self.monkeypatch.setattr(cache_module, "resolve_plugin", _resolve)
        request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))

        assert get_i18n_cache_region(request) is assembled
        assert list(calls) == [
            ("i18n_cache_region", Settings().i18n_cache_region.provider, I18nCacheRegion.contract_version)
        ]

    def test_ignores_unrelated_state_attribute(self) -> None:
        """装配态属性类型不符时按未装配处理。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del provider, expected_version
            calls.add(plugin_key)
            return MemoryI18nCacheRegion()

        self.monkeypatch.setattr(cache_module, "resolve_plugin", _resolve)
        state = SimpleNamespace(settings=Settings(), i18n_cache_region="not-a-region")

        get_i18n_cache_region(SimpleNamespace(app=SimpleNamespace(state=state)))

        assert list(calls) == ["i18n_cache_region"]
