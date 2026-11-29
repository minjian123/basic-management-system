"""占位缓存分域（Kiwi 2806）：不缓存、无副作用、版本号恒 0。

为什么钉住：占位实现是 `[cache].provider` 未配置时的落地件——它必须「什么都不做」而不是「假装命中」：
读恒未命中让调用方每次都回源（正确但慢），写恒空操作保证不会把内存撑大；若占位实现开始「缓存一点」，
无 Redis 环境下的语义就与真实实现分叉，排障时无法用「有没有缓存」解释现象。
"""

from __future__ import annotations

import pytest

from bms_core.cache.null import NullCacheRegion
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2806)


class TestNullRegion(UnitCase):
    """占位实现的行为面。"""

    async def test_reads_always_miss(self) -> None:
        """写空操作、读恒未命中、删恒返回假。"""
        region = NullCacheRegion()

        region.set("k", "v", 30)

        assert region.get("k") is None
        assert region.delete("k") is False

    async def test_version_stays_zero(self) -> None:
        """全局版本号恒 0（占位不跨实例协调，也不自增）。"""
        region = NullCacheRegion()

        assert region.get_global_version() == 0
        assert region.is_stale("k", 1) is True
        assert region.is_stale("k", 0) is False

    async def test_domain_and_placeholder_are_marked(self) -> None:
        """域简称固定 `null`，占位标记与实现名就位（启动期与文档可断言）。"""
        region = NullCacheRegion()

        assert region.domain == "null"
        assert region.placeholder is True
        assert region.plugin_name == "null"
        assert "占位" in region.describe()
