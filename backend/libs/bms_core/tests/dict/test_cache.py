"""字典缓存域实现（Kiwi 2768）：进程内实现与 Redis 两层实现的互斥锁与子集缓存。

为什么钉住：字典取数是表单页最高频的读，三防全靠这层——互斥锁防击穿、空结果短 TTL 防穿透、
TTL 抖动防雪崩；锁必须按令牌释放（否则先到者可能删掉后到者的锁，导致回源失控）；
子集缓存键用 `str(id)`（JSON / Redis 限制），键盘类型混用会让翻译恒定未命中。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import fakeredis
import fakeredis.aioredis
import pytest

from bms_core.cache.redis import RedisCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.dict.cache import MemoryDictCacheRegion, RedisDictCacheRegion
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2768)


class TestMemoryRegion(UnitCase):
    """进程内实现：L1 双分区 + 按租户版本 + 进程内锁。"""

    async def test_basic_proxy_and_version(self) -> None:
        """读写删代理 L1，版本按租户独立递增。"""
        region = MemoryDictCacheRegion()
        region.set("k1", "v1", 60)

        assert region.get("k1") == "v1"
        assert region.get_global_version() == 0
        assert await region.aincrease_version("t1") == 1
        assert await region.aversion("t1") == 1
        assert await region.aversion("t2") == 0
        assert region.delete("k1") is True
        assert region.get("k1") is None

    async def test_lock_is_exclusive_until_expired(self) -> None:
        """首获成功；未过期再取失败；过期后可再获。"""
        region = MemoryDictCacheRegion()

        assert await region.alock(None, "zh-CN", "role", "tok-a") is True
        assert await region.alock(None, "zh-CN", "role", "tok-b") is False

        region._locks.set(  # pyright: ignore[reportPrivateUsage]
            region.type_cache_key(None, "zh-CN", "role"), ("tok-a", 0.0)
        )
        assert await region.alock(None, "zh-CN", "role", "tok-b") is True

    async def test_release_requires_same_token(self) -> None:
        """无锁 / 令牌不符都不删；令牌一致才释放。"""
        region = MemoryDictCacheRegion()
        assert await region.arelease_lock(None, "zh-CN", "role", "tok-a") is False

        await region.alock(None, "zh-CN", "role", "tok-a")
        assert await region.arelease_lock(None, "zh-CN", "role", "tok-b") is False
        assert await region.arelease_lock(None, "zh-CN", "role", "tok-a") is True
        assert await region.alock(None, "zh-CN", "role", "tok-b") is True


class TestRedisRegion(UnitCase):
    """Redis 两层实现：L1 优先、共享层回填、SETNX 锁与 Lua 释放。"""

    async def setup_layer(self) -> None:
        """装 fakeredis 承载的两层区域（CI 无外部 Redis）。"""
        await super().setup_layer()
        self.sync = fakeredis.FakeRedis(decode_responses=True)
        self.async_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.shared = RedisCacheRegion(domain="dict", sync_client=self.sync, async_client=self.async_redis)
        self.region = RedisDictCacheRegion(redis_region=self.shared)

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        self.sync.flushall()
        await self.async_redis.flushall()
        self.sync.close()  # pyright: ignore[reportUnusedCoroutine]  # fakeredis 同步客户端的 close 为同步方法（存根按异步声明）
        await self.async_redis.aclose()
        await super().cleanup_layer()

    async def test_sync_contract_hits_l1_then_redis(self) -> None:
        """同步读写删两层同步；Redis 有值时可回填 L1。"""
        region = self.region
        region.set("k1", "v1", 60)
        assert region.get("k1") == "v1"
        assert self.sync.get("k1") is not None

        self.sync.set("k2", '"v2"')
        assert region.get("k2") == "v2"
        assert region.get("never") is None

        assert region.delete("k1") is True
        assert self.sync.get("k1") is None

    async def test_lifecycle_and_shared_region_exposed(self) -> None:
        """预热不建连、释放幂等；共享层可取出（供写路径 DEL / INCR）。"""
        assert self.region.redis_region is self.shared
        assert self.region.get_global_version() == 0
        await self.region.setup()
        await self.region.aclose()
        await self.region.aclose()

    async def test_type_cache_prefers_l1_then_shared(self) -> None:
        """类型读先 L1；L1 未命中读共享层并回填；删除清两层。"""
        region = self.region
        await region.aset_type(None, "zh-CN", "role", {"items": ["a"]}, 60)
        assert await region.aget_type(None, "zh-CN", "role") == {"items": ["a"]}

        key = region.type_cache_key(None, "zh-CN", "dept")
        await self.shared.aset(key, {"items": ["b"]}, 60)
        assert await region.aget_type(None, "zh-CN", "dept") == {"items": ["b"]}

        await region.adrop_type(None, "zh-CN", "role")
        assert await region.aget_type(None, "zh-CN", "role") is None
        assert await self.shared.aget(region.type_cache_key(None, "zh-CN", "role")) is None

    async def test_id_subset_merges_from_l1_or_shared(self) -> None:
        """子集回填与既有 L1 映射合并；L1 无则从共享层取合并。"""
        region = self.region
        await region.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({1: "甲"}))
        await region.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({2: "乙"}))
        assert dict(await region.aid_subset(None, "zh-CN", "role", ConcurrentStableList((1, 2, 3)))) == {
            1: "甲",
            2: "乙",
        }

        key = region.id_cache_key(None, "zh-CN", "dept")
        await self.shared.aset(key, {"5": "戊"}, 60)
        await region.aset_id_subset(None, "zh-CN", "dept", ConcurrentStableDict({6: "己"}))
        assert dict(await region.aid_subset(None, "zh-CN", "dept", ConcurrentStableList((5, 6)))) == {
            5: "戊",
            6: "己",
        }

        assert dict(await region.aid_subset(None, "zh-CN", "absent", ConcurrentStableList((1,)))) == {}

    async def test_id_subset_reads_shared_and_backfills_l1(self) -> None:
        """L1 未命中时读共享层并回填 L1（跨实例取到他人写入的映射）。"""
        region = self.region
        key = region.id_cache_key(None, "zh-CN", "post")
        await self.shared.aset(key, {"9": "壬"}, 60)

        assert dict(await region.aid_subset(None, "zh-CN", "post", ConcurrentStableList((9,)))) == {9: "壬"}
        assert region._l1.get(key) is not None  # pyright: ignore[reportPrivateUsage]

    async def test_version_reads_and_increments(self) -> None:
        """版本号读容忍整数 / 脏值；递增走 `INCR`。"""
        region = self.region
        key = region.version_cache_key("t1")

        await region.aincrease_version("t1")
        assert await region.aversion("t1") == 1
        await self.async_redis.set(key, "bad")
        assert await region.aversion("t1") == 0
        await self.async_redis.set(key, "7")
        assert await region.aversion("t1") == 7

    async def test_lock_uses_setnx_and_token_release(self) -> None:
        """首获成功、二次失败；令牌不符不释放，一致才释放。"""
        region = self.region

        assert await region.alock(None, "zh-CN", "role", "tok-a", 30) is True
        assert await region.alock(None, "zh-CN", "role", "tok-b", 30) is False
        assert await region.arelease_lock(None, "zh-CN", "role", "tok-b") is False
        assert await region.arelease_lock(None, "zh-CN", "role", "tok-a") is True
        assert await region.alock(None, "zh-CN", "role", "tok-b", 30) is True
