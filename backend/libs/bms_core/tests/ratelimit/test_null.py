"""占位限流（Kiwi 2822）：恒定放行、不计数。

为什么钉住：占位实现必须「放行且不计数」——若它偷偷计数或偶尔拒绝，未接真实限流的入口会莫名 429；
反过来它也不能假装有计数（`peek` 恒 0），否则「连续失败达阈值强制验证码」这类前置判断会被空数据
误导。它的存在意义是「明确表示限流未启用」，而不是「限流永远通过」的假象。
"""

from __future__ import annotations

import pytest

from bms_core.ratelimit.base import RateLimitRule
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2822)


class TestNullLimiter(UnitCase):
    """占位实现的行为面。"""

    async def test_check_always_allows_and_echoes_limit(self) -> None:
        """无论调用多少次都放行，剩余配额等于上限、无重置等待。"""
        limiter = NullRateLimiter()
        rule = RateLimitRule(limit=3)

        first = await limiter.check("k", rule)
        second = await limiter.check("k", rule)

        assert (first.allowed, first.limit, first.remaining, first.reset_after) == (True, 3, 3, 0)
        assert second.remaining == 3

    async def test_require_never_raises(self) -> None:
        """强制放行入口同样恒定通过（占位不拦截）。"""
        limiter = NullRateLimiter()

        decision = await limiter.require("k", RateLimitRule(limit=0))

        assert decision.allowed is True

    async def test_placeholder_metadata(self) -> None:
        """占位标记与实现名就位。"""
        limiter = NullRateLimiter()

        assert limiter.placeholder is True
        assert limiter.plugin_name == "null"
