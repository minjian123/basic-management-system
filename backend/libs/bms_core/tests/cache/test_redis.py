"""Redis 缓存分域（Kiwi 2807）：同步 / 异步双面 + 三防 + 统一降级。

为什么钉住：本实现是十个能力域的缓存底座，三处最容易出错且都不报错——
① 值经 JSON 序列化，脏值必须按**未命中**处理（否则反序列化异常会冲进业务栈）；
② TTL 必须带抖动（`ttl_with_jitter`）：同批写入的键在同一秒集中到期会把压力全砸回数据库；
③ Redis 不可用必须**降级为未命中 / 空操作**而不是抛错（缓存是旁路，不能把主流程拖死），
   但互斥锁取不到时要**放行**（宁可重复回源，也不能让入口整体拒客）。
"""

# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import json

import fakeredis
import fakeredis.aioredis
import pytest
from redis.exceptions import RedisError

from bms_core.cache.redis import JITTER_RATIO, RedisCacheRegion, _load, _to_int
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2807)

_VERSION_KEY = "bms:global:generic:version"
"""版本号键（按域 `generic` 拼）。"""


class _BrokenSyncRedis:
    """同步客户端：全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    def flushdb(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    def close(self) -> None:
        """关闭也失败（释放路径只记日志）。"""
        raise RedisError("close failed")


class _BrokenAsyncRedis:
    """异步客户端：全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def incr(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def eval(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def aclose(self) -> None:
        """关闭也失败（释放路径只记日志）。"""
        raise RedisError("close failed")


class _RegionCase(UnitCase):
    """公共前置：fakeredis 承载同步 / 异步两端（CI 无外部 Redis）。"""

    async def setup_layer(self) -> None:
        """建假客户端与 Region。"""
        await super().setup_layer()
        self.sync = fakeredis.FakeRedis(decode_responses=True)
        self.async_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.region = RedisCacheRegion(sync_client=self.sync, async_client=self.async_redis)

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        self.sync.flushall()
        await self.async_redis.flushall()
        self.sync.close()  # pyright: ignore[reportUnusedCoroutine]  # fakeredis 同步 close 为同步方法
        await self.async_redis.aclose()
        await super().cleanup_layer()


class TestPayloadCodec(UnitCase):
    """序列化与反序列化口径。"""

    async def test_load_tolerates_bytes_dirty_and_non_text(self) -> None:
        """未命中按空；bytes 解码；非文本原样返回；脏 JSON 按未命中。"""
        assert _load(None) is None
        assert _load(b'{"a": 1}') == {"a": 1}
        assert _load(7) == 7
        assert _load("{not json") is None

    async def test_int_conversion(self) -> None:
        """版本号容忍 bytes / 文本 / 脏值（脏值归 0）。"""
        assert _to_int(b"5") == 5
        assert _to_int("7") == 7
        assert _to_int("abc") == 0
        assert _to_int(None) == 0

    async def test_structured_collections_serialize_as_json(self) -> None:
        """基座集合嵌套值按 JSON 结构序列化（不因 `default=str` 退化为字符串）。"""
        from bms_core.cache.redis import _dump
        from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

        value = ConcurrentStableDict({"items": ConcurrentStableList([1, ConcurrentStableDict({"k": "v"})])})

        assert json.loads(_dump(value)) == {"items": [1, {"k": "v"}]}


class TestSyncContract(_RegionCase):
    """同步读写删与版本号。"""

    async def test_set_get_delete_round_trip(self) -> None:
        """值以 JSON 落 Redis 并可读回；删除返回真、再删返回假。"""
        self.region.set("k", {"a": 1}, 60)
        assert self.region.get("k") == {"a": 1}

        assert self.region.delete("k") is True
        assert self.region.delete("k") is False
        assert self.region.get("k") is None

    async def test_non_serializable_value_falls_back_to_text(self) -> None:
        """不可序列化值经 `default=str` 落文本（不抛错）。"""
        self.region.set("k", object(), 60)

        assert isinstance(self.region.get("k"), str)

    async def test_zero_ttl_writes_without_expiry(self) -> None:
        """TTL 非正表示不过期（不传 `ex`）。"""
        self.region.set("k", "v", 0)

        assert self.sync.ttl("k") == -1
        assert self.region.get("k") == "v"

    async def test_ttl_jitter_stays_within_ratio(self) -> None:
        """抖动落在基础值到「基础值 + 10%」之间；非正值原样返回。"""
        assert JITTER_RATIO == 0.1
        jittered = self.region.ttl_with_jitter()

        assert 300 <= jittered <= 330
        assert self.region.ttl_with_jitter(0) == 0
        assert self.region.ttl_with_jitter(-5) == -5

    async def test_global_version_reads_version_key(self) -> None:
        """版本号取 `bms:{租户|global}:{域}:version`。"""
        assert self.region.get_global_version() == 0

        self.sync.set(_VERSION_KEY, "7")

        assert self.region.get_global_version() == 7

    async def test_clear_drops_database(self) -> None:
        """清空当前库（测试 / 调试路径）。"""
        self.region.set("k", "v", 60)

        self.region.clear()

        assert self.sync.get("k") is None


class TestAsyncContract(_RegionCase):
    """异步读写删 / 原子自增 / 互斥锁。"""

    async def test_async_round_trip_and_increase(self) -> None:
        """异步写读删与原子自增就位；非正 TTL 不带上限。"""
        await self.region.aset("k", "v", 60)
        assert await self.region.aget("k") == "v"
        assert await self.region.aincrease("c") == 1
        assert await self.region.aincrease("c") == 2
        await self.region.aset("forever", "v", 0)
        assert await self.async_redis.ttl("forever") == -1

        assert await self.region.adelete("k") is True
        assert await self.region.adelete("k") is False
        assert await self.region.aget("k") is None

    async def test_mutex_lock_acquire_and_release(self) -> None:
        """`SET NX EX` 占用成功、重复占用失败；Lua 按令牌释放（不误删他锁）。"""
        assert await self.region.asetnx("lock", "token-a", 0) is True
        assert await self.region.asetnx("lock", "token-b", 30) is False

        assert await self.region.arelease_lock("lock", "token-b") is False
        assert await self.region.arelease_lock("lock", "token-a") is True
        assert await self.async_redis.get("lock") is None


class TestLifecycle(_RegionCase):
    """客户端取用与释放。"""

    async def test_injected_clients_are_used_as_is(self) -> None:
        """显式注入的客户端优先（本用例的假客户端即注入件）。"""
        assert self.region.sync_client is self.sync
        assert self.region.async_client is self.async_redis
        assert self.region.domain == "generic"

    async def test_lazy_clients_come_from_shared_instance(self) -> None:
        """未注入时取进程共享客户端（单进程同步 / 异步各一实例）。"""
        with install_fake_redis_client(key_prefix="bms") as shared:
            region = RedisCacheRegion(domain="dict")

            assert region.sync_client is shared.sync_client()
            assert region.async_client is shared.async_client()
            assert region.build_key("role", tenant="t1") == "bms:t1:dict:role"

    async def test_setup_warms_clients_only_when_url_given(self) -> None:
        """给了连接串即预热客户端引用；未给则跳过（不建连）。"""
        with install_fake_redis_client():
            warm = RedisCacheRegion(url="redis://127.0.0.1:6379/0")
            await warm.setup()
            assert warm.sync_client is not None
            await warm.aclose()

        cold = RedisCacheRegion()
        await cold.setup()

        assert cold.get("anything") is None

    async def test_close_is_idempotent_and_tolerates_failures(self) -> None:
        """释放可重复调用；关闭失败只记日志不抛出。"""
        healthy = RedisCacheRegion(
            sync_client=fakeredis.FakeRedis(decode_responses=True),
            async_client=fakeredis.aioredis.FakeRedis(decode_responses=True),
        )
        await healthy.aclose()
        await healthy.aclose()

        broken = RedisCacheRegion(sync_client=_BrokenSyncRedis(), async_client=_BrokenAsyncRedis())
        await broken.aclose()

        assert broken.get("k") is None


class TestDegrade(UnitCase):
    """Redis 不可用：读按未命中、写删空操作、锁放行，全部不抛错。"""

    async def setup_layer(self) -> None:
        """装坏客户端。"""
        await super().setup_layer()
        self.region = RedisCacheRegion(sync_client=_BrokenSyncRedis(), async_client=_BrokenAsyncRedis())

    async def test_sync_operations_degrade(self) -> None:
        """同步读 / 写 / 删 / 版本号 / 清库全部降级。"""
        self.region.set("k", "v", 60)

        assert self.region.get("k") is None
        assert self.region.delete("k") is False
        assert self.region.get_global_version() == 0
        self.region.clear()

    async def test_async_operations_degrade(self) -> None:
        """异步读 / 写 / 删 / 自增全部降级。"""
        await self.region.aset("k", "v", 60)

        assert await self.region.aget("k") is None
        assert await self.region.adelete("k") is False
        assert await self.region.aincrease("c") == 0

    async def test_mutex_degrades_to_allow(self) -> None:
        """互斥锁取不到时放行（宁可重复回源，不让入口整体拒客）。"""
        assert await self.region.asetnx("lock", "token", 30) is True
        assert await self.region.arelease_lock("lock", "token") is False
