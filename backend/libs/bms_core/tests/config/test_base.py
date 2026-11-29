"""系统参数取数契约与缓存域键（Kiwi 2759）：载荷值对象、取数契约、缓存域键与版本接口缺省实现。

为什么钉住：`sys_config` 的读链路只经这一层——键形态错一位（租户位 / 域 / 版本键）就会串租户或
永久命中旧值；缺省实现里「缺失不伪装成空串」「版本不一致即回源」两条口径一旦被覆写走样，
多实例下「改完不生效」会以最难查的方式出现。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.config import base as base_module
from bms_core.config.base import (
    CONFIG_CACHE_DOMAIN,
    BaseConfigSource,
    ConfigCacheEntry,
    ConfigCacheRegion,
    get_config_cache_region,
    get_config_source,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2759)


class _Source(BaseConfigSource):
    """只返回存在的键的取数实现（模拟真实源）。"""

    auto_register = False

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        self._values = values

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按 key 取存在的值。"""
        return ConcurrentStableDict({key: self._values[key] for key in keys if key in self._values})


class _Region(ConfigCacheRegion):
    """不覆写版本接口的缓存域（覆盖基类缺省实现）。"""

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
        """删内存表（返回是否删到）。"""
        if key not in self.data:
            return False
        self.data.delete(key)
        return True

    def get_global_version(self) -> int:
        """取版本号。"""
        return self.version


def _request() -> Any:
    """构造带装配配置的请求对象（只读提供者用）。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestEntry(UnitCase):
    """缓存载荷值对象。"""

    def test_defaults_are_empty_and_not_missing(self) -> None:
        """缺省值为空串、非缺失标记。"""
        entry = ConfigCacheEntry(version=3)

        assert (entry.version, entry.value, entry.missing) == (3, "", False)


class TestSource(UnitCase):
    """取数契约的批量与单键缺省实现。"""

    async def test_get_many_only_returns_existing_keys(self) -> None:
        """只返回存在的键（缺失键不出现，调用方回落代码默认）。"""
        source = _Source(ConcurrentStableDict({"a.b": "1"}))

        values = await source.get_many(ConcurrentStableList(("a.b", "c.d")))

        assert dict(values) == {"a.b": "1"}

    async def test_get_falls_back_to_default(self) -> None:
        """单键取值命中返回值，缺失回落 `default`。"""
        source = _Source(ConcurrentStableDict({"a.b": "1"}))

        assert await source.get("a.b", "def") == "1"
        assert await source.get("x.y", "def") == "def"


class TestRegionKeys(UnitCase):
    """缓存域键与版本一致性判定。"""

    async def test_domain_is_fixed(self) -> None:
        """域简称固定 `config`。"""
        assert _Region().domain == CONFIG_CACHE_DOMAIN == "config"

    async def test_keys_carry_domain_and_tenant(self) -> None:
        """参数键与版本键落在 `bms:{租户|global}:config:` 之后。"""
        region = _Region()

        assert region.config_key(None, "a.b") == "bms:global:config:a.b"
        assert region.config_key("t1", "a.b") == "bms:t1:config:a.b"
        assert region.version_key(None) == "bms:global:config:version"
        assert region.version_key("t1") == "bms:t1:config:version"

    async def test_version_current_follows_global_version(self) -> None:
        """版本一致即新鲜；全局版本变化后即陈旧。"""
        region = _Region()
        region.version = 2

        assert region.is_version_current(2, tenant=None) is True
        assert region.is_version_current(1, tenant=None) is False


class TestRegionDefaults(UnitCase):
    """按版本读写 / 缺失标记 / 删键 / 版本递增的缺省实现。"""

    async def test_aget_entry_reads_raw_string_payload(self) -> None:
        """命中裸字符串载荷时按期望版本包装返回（缺省实现不校验版本）。"""
        region = _Region()
        region.data.set("bms:global:config:a.b", "v1")

        entry = await region.aget_entry(None, "a.b", 5)

        assert entry is not None
        assert (entry.version, entry.value, entry.missing) == (5, "v1", False)

    async def test_aget_entry_ignores_non_string_payload(self) -> None:
        """非字符串载荷（结构化载荷）按未命中返回 None。"""
        region = _Region()
        region.data.set("bms:global:config:a.b", {"v": 1})

        assert await region.aget_entry(None, "a.b", 1) is None

    async def test_aget_value_at_treats_missing_as_none(self) -> None:
        """缺失标记与未命中都返回 None（缺失不伪装成空串）。"""
        region = _Region()

        assert await region.aget_value_at(None, "a.b", 1) is None
        region.data.set("bms:global:config:a.b", "v1")
        assert await region.aget_value_at(None, "a.b", 1) == "v1"

    async def test_aset_value_at_writes_value_key(self) -> None:
        """按版本写入落到参数键。"""
        region = _Region()

        await region.aset_value_at(None, "a.b", "v2", 3)

        assert region.data.get("bms:global:config:a.b") == "v2"

    async def test_aset_value_uses_current_version(self) -> None:
        """`aset_value` 取当前版本后写值。"""
        region = _Region()
        region.version = 4

        await region.aset_value(None, "a.b", "v2", 60)

        assert region.data.get("bms:global:config:a.b") == "v2"

    async def test_aget_value_uses_current_version(self) -> None:
        """`aget_value` 取当前版本后读值。"""
        region = _Region()
        region.version = 4
        region.data.set("bms:global:config:a.b", "v9")

        assert await region.aget_value(None, "a.b") == "v9"

    async def test_aset_missing_is_noop(self) -> None:
        """缺省不写负缓存（宁可不缓存缺失，也不把缺失伪装成空串）。"""
        region = _Region()

        await region.aset_missing(None, "a.b", 1, 30)

        assert dict(region.data) == {}

    async def test_adrop_value_deletes_key(self) -> None:
        """删键后读不到。"""
        region = _Region()
        region.data.set("bms:t1:config:a.b", "v1")

        await region.adrop_value("t1", "a.b")

        assert region.data.get("bms:t1:config:a.b") is None

    async def test_version_defaults_delegate_to_global_version(self) -> None:
        """版本读走全局版本号，递增缺省为当前 + 1（不改状态）。"""
        region = _Region()
        region.version = 7

        assert await region.aversion(None) == 7
        assert await region.aincrease_version(None) == 8
        assert region.version == 7


class TestProviders(UnitCase):
    """依赖注入提供者按装配配置解析实现。"""

    def test_config_source_provider(self) -> None:
        """取数提供者按 `config_source.provider` 解析并校验契约版本。"""
        sentinel = SimpleNamespace(name="source")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_config_source(_request()) is sentinel
        assert list(calls) == [("config_source", Settings().config_source.provider, BaseConfigSource.contract_version)]

    def test_config_cache_region_provider(self) -> None:
        """缓存域提供者按 `config_cache_region.provider` 解析并校验契约版本。"""
        sentinel = SimpleNamespace(name="region")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_config_cache_region(_request()) is cast("Any", sentinel)
        assert list(calls) == [
            ("config_cache_region", Settings().config_cache_region.provider, ConfigCacheRegion.contract_version)
        ]
