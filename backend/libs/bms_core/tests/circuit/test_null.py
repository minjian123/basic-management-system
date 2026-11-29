"""占位熔断器（Kiwi 2825）：恒定闭合、不计数。

为什么钉住：占位实现是「熔断尚未接真实计数」时的落地件——它必须恒定闭合放行且**不计数**
（包括失败计数），否则未接真实实现的依赖会被莫名断开；`state` 恒 `closed` 也让告警面板不会误报
「有依赖处于断开态」。它的语义是「这里没有熔断能力」，不是「熔断永远通过」的假象。
"""

from __future__ import annotations

import pytest

from bms_core.circuit.base import CircuitState
from bms_core.circuit.null import NullCircuitBreaker
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2825)


class TestNullBreaker(UnitCase):
    """占位实现的行为面。"""

    async def test_always_allows_and_stays_closed(self) -> None:
        """连续记录失败仍放行、状态恒闭合（占位不计数、不熔断）。"""
        breaker = NullCircuitBreaker()

        await breaker.record_failure("db")
        await breaker.record_failure("cache")
        await breaker.record_success("db")

        assert await breaker.allow("db") is True
        assert await breaker.state("db") is CircuitState.CLOSED

    async def test_placeholder_metadata(self) -> None:
        """占位标记与实现名就位。"""
        breaker = NullCircuitBreaker()

        assert breaker.placeholder is True
        assert breaker.plugin_name == "null"
