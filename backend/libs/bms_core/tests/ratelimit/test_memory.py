"""进程内固定窗口限流（Kiwi 2821）：计数 / 窗口过期 / 剩余与重置 / 只读窥视。

为什么钉住：固定窗口的语义必须与 Redis 实现一致，否则「单机跑得通、多机放不住」会来回打架——
① 窗口内计数只增、超限即拒（`allowed = count <= limit`）；
② 窗口到期**下次访问时重置**（不做后台清理，所以判定必须在读计数时做）；
③ `peek` 只读不自增（登录失败计数达到阈值就强制验证码，看一眼不能把计数推上去）。
"""

# pyright: reportAttributeAccessIssue=false

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bms_core.ratelimit.base import RateLimitRule
from bms_core.ratelimit.memory import MemoryRateLimiter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2821)


class _Clock:
    """可控时钟（替换模块级 `time`）。"""

    def __init__(self, now: float = 100.0) -> None:
        """初始化。

        Args:
            now: 起始时刻（秒）。
        """
        self.now = now

    def monotonic(self) -> float:
        """取当前时刻。

        Returns:
            float: 当前时刻（秒）。
        """
        return self.now


class _LimiterCase(UnitCase):
    """公共前置：装可控时钟与空限流器。"""

    async def setup_layer(self) -> None:
        """装入时钟替身。"""
        await super().setup_layer()
        self.clock = _Clock()
        self.monkeypatch.setattr("bms_core.ratelimit.memory.time", SimpleNamespace(monotonic=self.clock.monotonic))
        self.limiter = MemoryRateLimiter()


class TestCheck(_LimiterCase):
    """配额判定。"""

    async def test_counts_within_window(self) -> None:
        """窗口内逐次计数：首次剩余为上限减一，超限后拒绝且剩余为 0。"""
        rule = RateLimitRule(limit=2, window=60)

        first = await self.limiter.check("k", rule)
        second = await self.limiter.check("k", rule)
        third = await self.limiter.check("k", rule)

        assert (first.allowed, first.remaining) == (True, 1)
        assert (second.allowed, second.remaining) == (True, 0)
        assert (third.allowed, third.remaining) == (False, 0)
        assert 0 <= first.reset_after <= 60

    async def test_window_expiry_restarts_count(self) -> None:
        """窗口到期后计数从 1 重新开始（惰性重置）。"""
        rule = RateLimitRule(limit=1, window=10)
        assert (await self.limiter.check("k", rule)).allowed is True
        assert (await self.limiter.check("k", rule)).allowed is False

        self.clock.now += 11

        restarted = await self.limiter.check("k", rule)
        assert restarted.allowed is True
        assert restarted.remaining == 0

    async def test_zero_window_is_treated_as_one_second(self) -> None:
        """窗口传 0 按 1 秒处理（不给「永不过期」口子）。"""
        rule = RateLimitRule(limit=5, window=0)

        decision = await self.limiter.check("k", rule)

        assert decision.reset_after <= 1


class TestPeekAndReset(_LimiterCase):
    """只读窥视与计数清零。"""

    async def test_peek_does_not_increase(self) -> None:
        """未计数时窥视为 0；计数后窥视等于计数且不再增加。"""
        rule = RateLimitRule(limit=5)
        assert await self.limiter.peek("k") == 0

        await self.limiter.check("k", rule)
        await self.limiter.check("k", rule)

        assert await self.limiter.peek("k") == 2
        assert await self.limiter.peek("k") == 2

    async def test_peek_returns_zero_after_expiry(self) -> None:
        """窗口到期后窥视为 0（过期计数不返回旧值）。"""
        rule = RateLimitRule(limit=5, window=10)
        await self.limiter.check("k", rule)

        self.clock.now += 11

        assert await self.limiter.peek("k") == 0

    async def test_reset_clears_counter(self) -> None:
        """重置后计数归零（成功路径清零失败计数）。"""
        await self.limiter.check("k", RateLimitRule(limit=5))

        await self.limiter.reset("k")

        assert await self.limiter.peek("k") == 0

    async def test_clear_drops_all_counters(self) -> None:
        """清空全部计数（测试 / 调试路径）。"""
        await self.limiter.check("a", RateLimitRule(limit=5))
        await self.limiter.check("b", RateLimitRule(limit=5))

        self.limiter.clear()

        assert (await self.limiter.peek("a"), await self.limiter.peek("b")) == (0, 0)
