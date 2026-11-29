"""Redis 会话标记实现（Kiwi 2819）：键按租户派生 / 脏值按未命中 / 读降级。

为什么钉住：会话标记是「踢出即时生效」的唯一介质（多副本一致）。三处硬口径：
① 键必须按租户派生——租户位写错会让 A 租户读到 B 的会话（跨租户冒用）；
② 反序列化失败必须按**不存在**处理（脏值当已登录就等于放行一个已被踢出的会话）；
③ 读取失败按**未命中**并记日志（上层据此 fail-closed 拒绝），但**写入失败必须抛出**——
   写不进去却当成功，用户会「登录成功但每个请求都被踢」，比直接失败更难查。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import fakeredis.aioredis
import pytest
import redis.exceptions

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.session.redis import RedisSessionStore, _load
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2819)


class _BrokenAsyncRedis:
    """全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def exists(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")


class _StoreCase(UnitCase):
    """公共前置：fakeredis 承载。"""

    async def setup_layer(self) -> None:
        """建假客户端与存储。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.store = RedisSessionStore(client=self.redis)

    async def cleanup_layer(self) -> None:
        """清空键并释放客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()


class TestPayloadCodec(UnitCase):
    """序列化口径。"""

    async def test_load_tolerates_dirty_and_non_object(self) -> None:
        """未命中 / 脏 JSON / 非对象结构一律按未命中；bytes 先解码。"""
        assert _load(None) is None
        assert _load(b'{"user": "u1"}') == {"user": "u1"}
        assert _load('{"broken"') is None
        assert _load("[1, 2]") is None
        assert _load(5) is None


class TestSaveAndLoad(_StoreCase):
    """写入 / 读取 / 删除。"""

    async def test_explicit_tenant_drives_key(self) -> None:
        """给了租户位即用它拼键，读写删一致。"""
        await self.store.save("s-1", ConcurrentStableDict({"user": "u1"}), tenant="t1")

        assert await self.redis.exists("bms:t1:sess:s-1") == 1
        loaded = await self.store.load("s-1", tenant="t1")
        assert loaded is not None and dict(loaded) == {"user": "u1"}

        await self.store.delete("s-1", tenant="t1")
        assert await self.store.load("s-1", tenant="t1") is None

    async def test_tenant_falls_back_to_payload(self) -> None:
        """未给租户位时从载荷取租户；载荷也没有则落 `global`。"""
        await self.store.save("s-1", ConcurrentStableDict({"tenant": "t2"}), tenant="")

        assert await self.redis.exists("bms:t2:sess:s-1") == 1

        await self.store.save("s-2", ConcurrentStableDict({"user": "u1"}))

        assert await self.redis.exists("bms:global:sess:s-2") == 1

    async def test_zero_ttl_writes_without_expiry(self) -> None:
        """TTL 非正表示不过期（测试 / 调试路径）。"""
        await self.store.save("s-1", ConcurrentStableDict({"user": "u1"}), ttl=0)

        assert await self.redis.ttl("bms:global:sess:s-1") == -1

    async def test_missing_session_reads_as_none(self) -> None:
        """未写入的会话按不存在返回空。"""
        assert await self.store.load("absent") is None

    async def test_dirty_payload_is_a_miss(self) -> None:
        """库里的脏值（非 JSON）按不存在处理（不得当作已登录）。"""
        await self.redis.set("bms:global:sess:s-1", "{broken")

        assert await self.store.load("s-1") is None

    async def test_delete_is_idempotent(self) -> None:
        """重复删除不报错。"""
        await self.store.save("s-1", ConcurrentStableDict({"user": "u1"}))

        await self.store.delete("s-1")
        await self.store.delete("s-1")

        assert await self.store.load("s-1") is None


class TestBlacklist(_StoreCase):
    """令牌黑名单。"""

    async def test_blacklist_hit_and_ttl_floor(self) -> None:
        """写入带过期（TTL 下限 1 秒），存在即命中。"""
        await self.store.blacklist("bms:global:sess:bl-1", ttl=0)

        assert await self.redis.ttl("bms:global:sess:bl-1") >= 1
        assert await self.store.is_blacklisted("bms:global:sess:bl-1") is True

    async def test_unknown_key_is_not_blacklisted(self) -> None:
        """未写入的键按未命中。"""
        assert await self.store.is_blacklisted("bms:global:sess:absent") is False


class TestDegrade(UnitCase):
    """Redis 不可用：读按未命中并记日志；写向上暴露（由调用方判语义）。"""

    async def test_read_paths_degrade(self) -> None:
        """会话读取与黑名单判定降级为未命中。"""
        store = RedisSessionStore(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]

        assert await store.load("s-1") is None
        assert await store.is_blacklisted("bl-1") is False

    async def test_write_paths_raise(self) -> None:
        """写入 / 删除失败向上抛（登录态写不进去不能当成功）。"""
        store = RedisSessionStore(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]

        with pytest.raises(redis.exceptions.RedisError):
            await store.save("s-1", ConcurrentStableDict({"user": "u1"}))
        with pytest.raises(redis.exceptions.RedisError):
            await store.delete("s-1")
        with pytest.raises(redis.exceptions.RedisError):
            await store.blacklist("bl-1", ttl=30)


class TestLifecycle(UnitCase):
    """客户端取用与释放。"""

    async def test_lazy_client_comes_from_shared_instance(self) -> None:
        """未注入客户端时取进程共享客户端。"""
        with install_fake_redis_client():
            store = RedisSessionStore()

            assert store.client is not None
            await store.save("s-1", ConcurrentStableDict({"user": "u1"}))
            assert await store.load("s-1") is not None

    async def test_close_is_idempotent(self) -> None:
        """释放会关闭注入的客户端，且可重复调用（无客户端时也安全）。"""
        store = RedisSessionStore(client=fakeredis.aioredis.FakeRedis(decode_responses=True))

        await store.aclose()
        await store.aclose()

        assert store._client is None

        bare = RedisSessionStore()
        await bare.aclose()

        assert bare._client is None
