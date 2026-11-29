"""Redis 固定窗口限流（Kiwi 2823）：INCR + 首写 EXPIRE、降级兜底。

为什么钉住：限流是唯一「Redis 不可用仍可降级」的能力域——判据是**降级后语义仍正确**：
回落进程内计数仍有单机保护，而若改成 fail-closed，Redis 一次抖动就会把受保护入口整体拒客
（登录 / 验证码全挂）。因此这里必须验证：异常回落 + 降级标记置位（供告警）+ 恢复后标记复位。
"""

# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import fakeredis.aioredis
import pytest
import redis.exceptions

from bms_core.ratelimit.base import RateLimitRule
from bms_core.ratelimit.redis import RedisRateLimiter
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2823)


class _BrokenAsyncRedis:
    """全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def incr(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def expire(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def ttl(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def aclose(self) -> None:
        """关闭成功（释放路径要能走完）。"""


class _LimiterCase(UnitCase):
    """公共前置：fakeredis 承载。"""

    async def setup_layer(self) -> None:
        """建假客户端与限流器。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.limiter = RedisRateLimiter(client=self.redis)

    async def cleanup_layer(self) -> None:
        """清空键并释放客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()


class TestCheck(_LimiterCase):
    """固定窗口计数。"""

    async def test_counts_and_sets_window_ttl(self) -> None:
        """首次计数即设窗口过期；逐次自增，超限即拒。"""
        rule = RateLimitRule(limit=2, window=60)

        first = await self.limiter.check("k", rule)
        second = await self.limiter.check("k", rule)
        third = await self.limiter.check("k", rule)

        assert (first.allowed, first.remaining) == (True, 1)
        assert (second.allowed, second.remaining) == (True, 0)
        assert (third.allowed, third.remaining) == (False, 0)
        assert 0 < first.reset_after <= 60

    async def test_zero_window_is_treated_as_one_second(self) -> None:
        """窗口传 0 按 1 秒落过期（不给永不过期口子）。"""
        decision = await self.limiter.check("k", RateLimitRule(limit=5, window=0))

        assert decision.reset_after <= 1


class TestPeekAndReset(_LimiterCase):
    """只读窥视与清零。"""

    async def test_peek_reads_counter_without_increasing(self) -> None:
        """窥视读当前计数且不自增；缺失与非数值都为 0。"""
        rule = RateLimitRule(limit=5)
        assert await self.limiter.peek("k") == 0

        await self.limiter.check("k", rule)
        await self.limiter.check("k", rule)

        assert await self.limiter.peek("k") == 2
        assert await self.limiter.peek("k") == 2

        await self.redis.set("dirty", "abc")
        assert await self.limiter.peek("dirty") == 0

    async def test_reset_deletes_counter(self) -> None:
        """重置即删计数键（成功路径清零失败计数）。"""
        await self.limiter.check("k", RateLimitRule(limit=5))

        await self.limiter.reset("k")

        assert await self.limiter.peek("k") == 0


class TestDegrade(UnitCase):
    """Redis 不可用：回落进程内实现并置降级标记，恢复后复位。"""

    async def test_check_falls_back_to_memory(self) -> None:
        """异常回落进程内限流（单机仍有保护），且标记降级。"""
        limiter = RedisRateLimiter(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]
        rule = RateLimitRule(limit=1, window=60)

        first = await limiter.check("k", rule)
        second = await limiter.check("k", rule)

        assert first.allowed is True
        assert second.allowed is False
        assert limiter.is_degraded is True

    async def test_reset_and_peek_fall_back(self) -> None:
        """重置与窥视同样回落进程内实现（不抛错）。"""
        limiter = RedisRateLimiter(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]

        await limiter.reset("k")

        assert await limiter.peek("k") == 0

    async def test_degraded_flag_resets_after_recovery(self) -> None:
        """恢复后降级标记复位（供指标判定「已恢复」）。"""
        limiter = RedisRateLimiter(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]
        rule = RateLimitRule(limit=5)
        await limiter.check("k", rule)
        assert limiter.is_degraded is True

        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
        limiter._client = fake  # pyright: ignore[reportPrivateUsage]

        decision = await limiter.check("k", rule)

        assert decision.allowed is True
        assert limiter.is_degraded is False
        await fake.aclose()


class TestLifecycle(UnitCase):
    """客户端取用与释放。"""

    async def test_lazy_client_comes_from_shared_instance(self) -> None:
        """未注入客户端时取进程共享客户端。"""
        with install_fake_redis_client():
            limiter = RedisRateLimiter()

            assert limiter.client is not None
            assert (await limiter.check("k", RateLimitRule(limit=1))).allowed is True

    async def test_close_is_idempotent(self) -> None:
        """释放会关闭注入的客户端，且可重复调用（无客户端时也安全）。"""
        limiter = RedisRateLimiter(client=fakeredis.aioredis.FakeRedis(decode_responses=True))

        await limiter.aclose()
        await limiter.aclose()

        assert limiter._client is None  # pyright: ignore[reportPrivateUsage]

        bare = RedisRateLimiter()
        await bare.aclose()

        assert bare._client is None  # pyright: ignore[reportPrivateUsage]
