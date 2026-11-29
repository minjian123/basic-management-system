"""进程内缓存分域（Kiwi 2805）：LRU 淘汰 / TTL 惰性过期 / 版本号。

为什么钉住：内存 Region 是「无 Redis 环境」与字典域 L1 的默认承载，淘汰顺序与过期判定错了不会报错，
只会表现为「明明写过却读不到」或「进程内存持续增长」。TTL 判定的关键是**惰性**——读的时候才判、
判到即删，因此过期键不会因为没人读就堆着；LRU 判定的关键是**读也算用**（命中要刷新顺序）。
"""

# pyright: reportAttributeAccessIssue=false

from __future__ import annotations

import pytest

from bms_core.cache.memory import DEFAULT_MAX_ITEMS, MemoryCacheRegion
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2805)

_DEFAULT_TTL = 300
"""缺省 TTL（秒；契约值，改动须同步计划与设计）。"""


class _Clock:
    """可控时钟（替换模块级 `monotonic`，不靠真实等待）。"""

    def __init__(self, now: float = 100.0) -> None:
        """初始化。

        Args:
            now: 起始时刻（秒）。
        """
        self.now = now

    def __call__(self) -> float:
        """取当前时刻。

        Returns:
            float: 当前时刻（秒）。
        """
        return self.now


class _RegionCase(UnitCase):
    """公共前置：替掉模块时钟，便于确定性地验证过期与 LRU。"""

    async def setup_layer(self) -> None:
        """装入可控时钟。"""
        await super().setup_layer()
        self.clock = _Clock()
        self.monkeypatch.setattr("bms_core.cache.memory.monotonic", self.clock)


class TestReadWrite(_RegionCase):
    """读写删与命中刷新。"""

    async def test_set_get_delete_round_trip(self) -> None:
        """写入后可读、删除返回真、再删返回假、读未命中返回空。"""
        region = MemoryCacheRegion()

        assert region.get("absent") is None
        region.set("k", "v", 30)
        assert region.get("k") == "v"
        assert region.delete("k") is True
        assert region.delete("k") is False
        assert region.get("k") is None

    async def test_domain_defaults_and_override(self) -> None:
        """域简称缺省 `memory`，可指定；分域影响 key 拼接。"""
        assert MemoryCacheRegion().domain == "memory"
        assert MemoryCacheRegion(domain="dict").build_key("role") == "bms:global:dict:role"

    async def test_clear_drops_every_entry(self) -> None:
        """清空后全部条目读为空、删除返回假。"""
        region = MemoryCacheRegion()
        region.set("a", 1, 30)
        region.set("b", 2, 30)

        region.clear()

        assert (region.get("a"), region.get("b")) == (None, None)
        assert region.delete("a") is False


class TestExpiry(_RegionCase):
    """TTL 语义：缺省取 default_ttl，非正数不过期，到期即删。"""

    async def test_default_ttl_is_applied(self) -> None:
        """未给 TTL 时按缺省 300 秒到期。"""
        region = MemoryCacheRegion()
        region.set("k", "v")

        self.clock.now += _DEFAULT_TTL - 1
        assert region.get("k") == "v"
        self.clock.now += 2
        assert region.get("k") is None

    async def test_non_positive_ttl_never_expires(self) -> None:
        """TTL 为 0 / 负数表示不过期（版本号键依赖此语义）。"""
        region = MemoryCacheRegion()
        region.set("zero", "v", 0)
        region.set("negative", "v", -5)

        self.clock.now += 10_000

        assert region.get("zero") == "v"
        assert region.get("negative") == "v"

    async def test_expired_entry_is_removed_on_read(self) -> None:
        """过期条目在读时被删除，随后删除返回假（不残留）。"""
        region = MemoryCacheRegion()
        region.set("k", "v", 5)

        self.clock.now += 5

        assert region.get("k") is None
        assert region.delete("k") is False


class TestCapacity(_RegionCase):
    """条目上限与 LRU 淘汰顺序。"""

    async def test_oldest_entry_is_evicted(self) -> None:
        """超出上限淘汰最早写入的一条。"""
        region = MemoryCacheRegion(max_items=2)
        region.set("a", 1, 30)
        region.set("b", 2, 30)

        region.set("c", 3, 30)

        assert (region.get("a"), region.get("b"), region.get("c")) == (None, 2, 3)

    async def test_read_refreshes_lru_order(self) -> None:
        """命中会刷新顺序：被读过的那条不是最先淘汰的。"""
        region = MemoryCacheRegion(max_items=2)
        region.set("a", 1, 30)
        region.set("b", 2, 30)
        assert region.get("a") == 1

        region.set("c", 3, 30)

        assert (region.get("a"), region.get("b")) == (1, None)

    async def test_limit_is_normalized_to_one(self) -> None:
        """上限传 0 按 1 处理（只留最新一条）；缺省上限为 1024。"""
        region = MemoryCacheRegion(max_items=0)
        region.set("a", 1, 30)

        region.set("b", 2, 30)

        assert (region.get("a"), region.get("b")) == (None, 2)
        assert DEFAULT_MAX_ITEMS == 1024


class TestVersion(UnitCase):
    """全局版本号：只增不清，清空条目不回退版本。"""

    async def test_bump_and_clear(self) -> None:
        """版本从 0 起逐次递增；清空条目后版本不变。"""
        region = MemoryCacheRegion()
        region.set("k", 1, 30)

        assert region.get_global_version() == 0
        assert region.bump_version() == 1
        assert region.bump_version() == 2
        region.clear()

        assert region.get_global_version() == 2
        assert region.get("k") is None
