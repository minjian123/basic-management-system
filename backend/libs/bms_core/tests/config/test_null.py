"""系统参数占位实现（Kiwi 2763）：空取数与空缓存域，不连库、不连 Redis。

为什么钉住：`null` 是未接入真实源时的默认提供者，语义必须是「恒空 + 恒未命中 + 版本恒 0」——
把缺失伪装成空串、或让写入生效，都会让上层在占位期拿到看似有效的数据。
"""

from __future__ import annotations

import pytest

from bms_core.config.base import ConfigCacheEntry
from bms_core.config.null import NullConfigCacheRegion, NullConfigSource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2763)


class TestNullSource(UnitCase):
    """占位取数：恒空结果。"""

    async def test_get_many_is_always_empty(self) -> None:
        """批量取数恒空（调用方回落代码默认表）。"""
        source = NullConfigSource()

        assert dict(await source.get_many(ConcurrentStableList(("a.b", "c.d")))) == {}

    async def test_get_falls_back_to_default(self) -> None:
        """单键取数恒回落默认值。"""
        source = NullConfigSource()

        assert await source.get("a.b", "def") == "def"


class TestNullRegion(UnitCase):
    """占位缓存域：恒未命中 / 空写 / 版本恒 0。"""

    async def test_reads_miss_and_writes_are_dropped(self) -> None:
        """写与删都不生效，读恒未命中。"""
        region = NullConfigCacheRegion()

        await region.aset_value_at(None, "a.b", "v1", 1)
        assert region.get("bms:global:config:a.b") is None
        assert await region.aget_entry(None, "a.b", 1) is None
        assert region.delete("bms:global:config:a.b") is False
        region.set("k", "v", 10)
        assert region.get("k") is None

    async def test_version_is_always_zero(self) -> None:
        """全局版本号恒 0，递增缺省仍为 1。"""
        region = NullConfigCacheRegion()

        assert region.get_global_version() == 0
        assert await region.aversion(None) == 0
        assert await region.aincrease_version(None) == 1

    async def test_keys_still_follow_domain(self) -> None:
        """键构造与基类一致（占位不改 key 规范）。"""
        region = NullConfigCacheRegion()

        assert region.domain == "config"
        assert region.config_key("t9", "a.b") == "bms:t9:config:a.b"
        assert await region.aget_value_at(None, "a.b", 1) is None
        assert ConfigCacheEntry(version=0).missing is False
