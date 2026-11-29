"""系统参数缓存域实现（Kiwi 2760）：进程内实现与 Redis 两层实现的版本语义。

为什么钉住：参数缓存载荷**带写入时版本**，读取时版本不一致即丢弃回源——这是「写方 DEL + INCR 后
其它实例下一次读就生效」的唯一保证；这条一旦退化成「只比 TTL」，多实例下就会出现
「改了参数某些节点永远读旧值」的故障。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import fakeredis
import fakeredis.aioredis
import pytest

from bms_core.cache.redis import RedisCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion, RedisConfigCacheRegion
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2760)


class TestMemoryRegion(UnitCase):
    """进程内实现：值 + 按租户版本。"""

    async def test_basic_proxy_and_version(self) -> None:
        """读写删代理内存区，版本按租户独立递增。"""
        region = MemoryConfigCacheRegion()
        region.set("k1", "v1", 30)

        assert region.get("k1") == "v1"
        assert region.get_global_version() == 0
        assert await region.aversion("t1") == 0
        assert await region.aincrease_version("t1") == 1
        assert await region.aversion("t1") == 1
        assert await region.aversion("t2") == 0
        assert region.delete("k1") is True
        assert region.get("k1") is None

    async def test_entry_matches_only_same_version(self) -> None:
        """同版本命中；版本不一致即丢弃（并删键），版本 0 时不比对。"""
        region = MemoryConfigCacheRegion()

        await region.aset_value_at("t1", "a.b", "v1", 3)
        assert (await region.aget_entry("t1", "a.b", 3)) is not None
        assert await region.aget_entry("t1", "a.b", 4) is None
        assert region.get(region.config_key("t1", "a.b")) is None

        await region.aset_value_at("t1", "c.d", "v2", 5)
        assert (await region.aget_entry("t1", "c.d", 0)) is not None

    async def test_missing_marker_reads_as_none(self) -> None:
        """缺失标记写入后按版本读出仍是 None（不伪装成空串）。"""
        region = MemoryConfigCacheRegion()

        await region.aset_missing("t1", "a.b", 2, 30)

        entry = await region.aget_entry("t1", "a.b", 2)
        assert entry is not None
        assert (entry.missing, entry.value) == (True, "")
        assert await region.aget_value_at("t1", "a.b", 2) is None

    async def test_dirty_payloads_are_treated_as_miss(self) -> None:
        """旧格式字符串 / 非对象 / 版本非整数 / 值非文本一律按未命中。"""
        region = MemoryConfigCacheRegion()
        key = region.config_key("t1", "a.b")

        for payload in ("legacy", {"value": "v"}, {"v": True, "value": "v"}, {"v": 1, "value": 5}):
            region.set(key, payload)
            assert await region.aget_entry("t1", "a.b", 1) is None, payload

    async def test_soft_missing_flag_is_tolerant(self) -> None:
        """`missing` 非布尔时按真假值归一（脏载荷不炸读路径）。"""
        region = MemoryConfigCacheRegion()
        region.set(region.config_key("t1", "a.b"), {"v": 1, "value": "v", "missing": 1})

        entry = await region.aget_entry("t1", "a.b", 1)

        assert entry is not None
        assert entry.missing is True


class TestRedisRegion(UnitCase):
    """Redis 两层实现：L1 优先、Redis 回填、版本键自增。"""

    async def setup_layer(self) -> None:
        """装 fakeredis 承载的两层区域（CI 无外部 Redis）。"""
        await super().setup_layer()
        self.sync = fakeredis.FakeRedis(decode_responses=True)
        self.async_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.shared = RedisCacheRegion(domain="config", sync_client=self.sync, async_client=self.async_redis)
        self.region = RedisConfigCacheRegion(redis_region=self.shared)

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        self.sync.flushall()
        await self.async_redis.flushall()
        self.sync.close()  # pyright: ignore[reportUnusedCoroutine]  # fakeredis 同步客户端的 close 为同步方法（存根按异步声明）
        await self.async_redis.aclose()
        await super().cleanup_layer()

    async def test_sync_contract_hits_l1_then_redis(self) -> None:
        """同步读先 L1；未命中读 Redis 并回填 L1；写与删两层同步。"""
        region = self.region
        region.set("k1", "v1", 60)
        assert region.get("k1") == "v1"
        assert self.sync.get("k1") is not None

        self.sync.set("k2", '"v2"')
        assert region.get("k2") == "v2"
        assert region.get("k2") == "v2"

        assert region.delete("k1") is True
        assert region.get("k1") is None
        assert self.sync.get("k1") is None

    async def test_global_version_reads_redis(self) -> None:
        """全局版本号取自 Redis 版本键。"""
        self.sync.set("bms:global:config:version", "3")

        assert self.region.get_global_version() == 3

    async def test_lifecycle_hooks_are_idempotent(self) -> None:
        """预热不建连；释放可重复调用。"""
        await self.region.setup()
        await self.region.aclose()
        await self.region.aclose()

    async def test_entry_prefers_l1_and_evicts_stale_version(self) -> None:
        """L1 命中同版本直接返回；版本不符则删 L1 并回源 Redis。"""
        region = self.region
        await region.aset_value_at("t1", "a.b", "v1", 2, 60)
        assert (await region.aget_entry("t1", "a.b", 2)) is not None

        assert await region.aget_entry("t1", "a.b", 3) is None
        assert region._l1.get(region.config_key("t1", "a.b")) is None  # pyright: ignore[reportPrivateUsage]
        assert await self.shared.aget(region.config_key("t1", "a.b")) is None

    async def test_entry_falls_back_to_redis_and_backfills_l1(self) -> None:
        """L1 未命中时读 Redis；版本一致则回填 L1 并返回。"""
        region = self.region
        key = region.config_key("t1", "a.b")
        await self.shared.aset(key, {"v": 4, "value": "v4", "missing": False}, 60)

        entry = await region.aget_entry("t1", "a.b", 4)

        assert entry is not None
        assert entry.value == "v4"
        assert region._l1.get(key) is not None  # pyright: ignore[reportPrivateUsage]

    async def test_entry_shared_version_mismatch_is_dropped(self) -> None:
        """Redis 命中的载荷版本不符时删除共享键并返回空。"""
        region = self.region
        key = region.config_key("t1", "a.b")
        await self.shared.aset(key, {"v": 4, "value": "v4"}, 60)

        assert await region.aget_entry("t1", "a.b", 5) is None
        assert await self.shared.aget(key) is None

    async def test_missing_marker_written_to_both_layers(self) -> None:
        """缺失标记同时写 L1 与 Redis。"""
        region = self.region

        await region.aset_missing("t1", "a.b", 1, 30)

        assert await region.aget_value_at("t1", "a.b", 1) is None
        assert await self.shared.aget(region.config_key("t1", "a.b")) is not None

    async def test_drop_value_removes_both_layers(self) -> None:
        """删参数键同时清 L1 与 Redis。"""
        region = self.region
        await region.aset_value_at("t1", "a.b", "v1", 1, 60)

        await region.adrop_value("t1", "a.b")

        assert region._l1.get(region.config_key("t1", "a.b")) is None  # pyright: ignore[reportPrivateUsage]
        assert await self.shared.aget(region.config_key("t1", "a.b")) is None

    async def test_version_reads_and_increments_redis_key(self) -> None:
        """版本号读容忍整数 / 数字串 / 布尔 / 脏值；递增走 `INCR`。"""
        region = self.region
        key = region.version_key("t1")

        assert await region.aversion("t1") == 0
        await self.async_redis.set(key, "5")
        assert await region.aversion("t1") == 5
        await self.async_redis.set(key, "-3")
        assert await region.aversion("t1") == -3
        await self.async_redis.set(key, "true")
        assert await region.aversion("t1") == 0
        await self.async_redis.set(key, '"abc"')
        assert await region.aversion("t1") == 0
        await self.async_redis.set(key, '"7"')
        assert await region.aversion("t1") == 7
        await self.async_redis.delete(key)
        assert await region.aincrease_version("t1") == 1
        assert await region.aincrease_version("t1") == 2

    async def test_sync_miss_and_l1_only_delete(self) -> None:
        """同步读未命中返回 None；仅 L1 有的键删除仍算删到。"""
        region = self.region

        assert region.get("never-written") is None
        region._l1.set("only-l1", "x")  # pyright: ignore[reportPrivateUsage]
        assert region.delete("only-l1") is True

    async def test_shared_region_and_absent_entry(self) -> None:
        """共享层可取出（供写路径 DEL / INCR）；两层都没有时按未命中返回。"""
        assert self.region.redis_region is self.shared
        assert await self.region.aget_entry("t1", "absent", 1) is None
