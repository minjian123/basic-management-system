"""Redis 分布式锁（Kiwi 2815）：令牌校验 + 等待轮询 + fail-closed 不降级。

为什么钉住：多副本互斥**只能**由 Redis 承担。三处硬口径：
① 释放 / 续租必须走 Lua 比对令牌——否则「A 超时后 B 拿到锁，A 醒来把 B 的锁删了」；
② Redis 不可用时**必须抛 `10012`**，不能悄悄降级成进程内锁：降级后两个副本各自持有「同一把锁」，
   互斥直接消失，而这种失效在日志里只表现为一条告警；
③ 等待要有截止（`wait=0` 立刻返回空），否则入口会在锁上无限挂住。
"""

# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import fakeredis.aioredis
import pytest
import redis.exceptions

from bms_core.core.exceptions import RedisUnavailableError
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.redis import RedisDistributedLock
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2815)


class _BrokenAsyncRedis:
    """全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def eval(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def aclose(self) -> None:
        """关闭成功（释放路径要能走完）。"""


class _UnavailableAsyncRedis:
    """直接抛 `RedisUnavailableError`（模拟共享客户端未就绪）。"""

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛不可用。"""
        del args, kwargs
        raise RedisUnavailableError("未启用")

    async def eval(self, *args: object, **kwargs: object) -> object:
        """恒抛不可用。"""
        del args, kwargs
        raise RedisUnavailableError("未启用")


class _LockCase(UnitCase):
    """公共前置：fakeredis 承载（含 Lua，不连外部 Redis）。"""

    async def setup_layer(self) -> None:
        """建假客户端与锁。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.lock = RedisDistributedLock(client=self.redis)

    async def cleanup_layer(self) -> None:
        """清空键并释放客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()


class TestAcquire(_LockCase):
    """获取：`SET NX EX`。"""

    async def test_acquire_sets_key_with_ttl(self) -> None:
        """首次拿到令牌并写入带过期的键；占用期间第二次立即返回空。"""
        token = await self.lock.acquire("k", ttl=30)

        assert token
        assert await self.redis.get("k") == token
        assert await self.redis.ttl("k") > 0
        assert await self.lock.acquire("k") is None

    async def test_wait_polls_then_gives_up(self) -> None:
        """占用期间带等待：轮询到截止即返回空。"""
        assert await self.lock.acquire("k", ttl=30) is not None

        assert await self.lock.acquire("k", wait=0.06) is None

    async def test_ttl_is_at_least_one_second(self) -> None:
        """TTL 传 0 按 1 秒落过期（不给永不过期口子）。"""
        assert await self.lock.acquire("k", ttl=0) is not None

        assert await self.redis.ttl("k") >= 1


class TestReleaseAndExtend(_LockCase):
    """释放与续租：Lua 按令牌判定。"""

    async def test_release_only_with_own_token(self) -> None:
        """自己的令牌释放成功；他人令牌（含已删键）返回假。"""
        token = await self.lock.acquire("k", ttl=30)
        assert token is not None

        assert await self.lock.release("k", "other-token") is False
        assert await self.lock.release("k", token) is True
        assert await self.redis.get("k") is None
        assert await self.lock.release("k", token) is False

    async def test_extend_only_with_own_token(self) -> None:
        """自己的令牌续租成功并重置 TTL；他人令牌返回假。"""
        token = await self.lock.acquire("k", ttl=5)
        assert token is not None

        assert await self.lock.extend("k", "other-token", ttl=30) is False
        assert await self.lock.extend("k", token, ttl=0) is True
        assert await self.redis.ttl("k") >= 1


class TestFailClosed(UnitCase):
    """Redis 不可用：一律抛 `10012`，不降级进程内锁。"""

    async def test_acquire_release_extend_raise(self) -> None:
        """三处命令异常都转成 `RedisUnavailableError`（不静默降级）。"""
        lock = RedisDistributedLock(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]

        with pytest.raises(RedisUnavailableError) as acquire_exc:
            await lock.acquire("k")
        with pytest.raises(RedisUnavailableError) as release_exc:
            await lock.release("k", "token")
        with pytest.raises(RedisUnavailableError) as extend_exc:
            await lock.extend("k", "token")

        self.assert_error(acquire_exc.value, code=10012)
        assert acquire_exc.value.data == {"op": "acquire"}
        assert release_exc.value.data == {"op": "release"}
        assert extend_exc.value.data == {"op": "extend"}

    async def test_unavailable_error_passes_through(self) -> None:
        """共享客户端未就绪抛的 `RedisUnavailableError` 原样透传（不二次包装）。"""
        lock = RedisDistributedLock(client=_UnavailableAsyncRedis())  # pyright: ignore[reportArgumentType]

        with pytest.raises(RedisUnavailableError):
            await lock.acquire("k")
        with pytest.raises(RedisUnavailableError):
            await lock.release("k", "token")
        with pytest.raises(RedisUnavailableError):
            await lock.extend("k", "token")

    async def test_degraded_flag_resets_after_recovery(self) -> None:
        """恢复后降级标记复位（供指标 / 告警判定「已恢复」）。"""
        lock = RedisDistributedLock(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]
        with pytest.raises(RedisUnavailableError):
            await lock.acquire("k")
        assert lock._degraded is True  # pyright: ignore[reportPrivateUsage]
        # 已处于降级态时再次失败不再重复告警（同一故障只报一次，避免刷日志）
        with pytest.raises(RedisUnavailableError):
            await lock.acquire("k")

        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
        lock._client = fake  # pyright: ignore[reportPrivateUsage]

        assert await lock.acquire("k") is not None
        assert lock._degraded is False  # pyright: ignore[reportPrivateUsage]
        await fake.aclose()


class TestLifecycle(UnitCase):
    """客户端取用与释放。"""

    async def test_fallback_parameter_is_kept_but_unused(self) -> None:
        """`fallback` 参数仅为兼容既有构造保留（缺省与显式传入都不参与判定）。"""
        fallback = MemoryDistributedLock()
        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)

        with_fallback = RedisDistributedLock(client=fake, fallback=fallback)
        without = RedisDistributedLock(client=fake)

        assert with_fallback._fallback is fallback  # pyright: ignore[reportPrivateUsage]
        assert isinstance(without._fallback, MemoryDistributedLock)  # pyright: ignore[reportPrivateUsage]
        await fake.aclose()

    async def test_lazy_client_comes_from_shared_instance(self) -> None:
        """未注入客户端时取进程共享客户端；释放后客户端引用清空。"""
        with install_fake_redis_client():
            lock = RedisDistributedLock()

            assert lock.client is not None
            assert await lock.acquire("k") is not None
            await lock.aclose()

            assert lock._client is None  # pyright: ignore[reportPrivateUsage]

    async def test_close_is_idempotent(self) -> None:
        """释放可重复调用（无客户端时也安全）。"""
        lock = RedisDistributedLock()

        await lock.aclose()
        await lock.aclose()

        assert lock._client is None  # pyright: ignore[reportPrivateUsage]
