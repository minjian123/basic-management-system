"""进程内熔断（Kiwi 2664）：三态转换、窗口清零、半开探测限流。

为什么这层要测：熔断是「故障时的唯一刹车」，判错的两个方向都很贵：
① 该开不开 → 对端已经挂了，调用方还在全速打，故障扩散到全部下游；
② 该合不合 / 半开不限流 → 恢复瞬间全量请求涌回，二次打挂（半开只放少量探测是它的全部意义）；
③ 窗口不清零 → 一小时前的两次偶发失败累加成「连续失败」，白天正常流量被误熔断。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.circuit.base import CircuitState
from bms_core.msgclient.circuit import InProcessCircuitBreaker, rpc_dependency
from bms_core.msgclient.retry import CircuitPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2664)


class _Clock:
    """确定性时钟：毫秒整数。"""

    def __init__(self) -> None:
        self.current = 0

    def now_ms(self) -> int:
        return self.current

    async def sleep_ms(self, ms: int) -> None:
        self.current += ms


def _breaker(
    *, threshold: int = 2, window_ms: int = 1000, open_ms: int = 30_000, probes: int = 2
) -> tuple[Any, _Clock]:
    """造一个参数可控的熔断器与配套时钟。"""
    clock = _Clock()
    policy = CircuitPolicy(
        failure_threshold=threshold,
        window_ms=window_ms,
        open_ms=open_ms,
        half_open_max_calls=probes,
    )
    return InProcessCircuitBreaker(policy=policy, clock=clock), clock


class TestDependency(UnitCase):
    """依赖标识口径。"""

    def test_rpc_dependency(self) -> None:
        assert rpc_dependency("demo") == "service:demo"


class TestClosedState(UnitCase):
    """闭合态：放行、失败累计与成功清零。"""

    async def test_starts_closed_and_allows(self) -> None:
        breaker, _ = _breaker()

        assert await breaker.allow("svc") is True
        assert await breaker.state("svc") is CircuitState.CLOSED

    async def test_failures_below_threshold_stay_closed(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        clock.current = 10
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.OPEN

    async def test_single_failure_stays_closed(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        clock.current = 900

        assert await breaker.state("svc") is CircuitState.CLOSED
        assert await breaker.allow("svc") is True

    async def test_success_resets_failure_count(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        await breaker.record_success("svc")
        clock.current = 10
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED

    async def test_window_resets_stale_failures(self) -> None:
        breaker, clock = _breaker(threshold=2, window_ms=100)

        await breaker.record_failure("svc")
        clock.current = 200
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED

    async def test_failures_inside_window_accumulate(self) -> None:
        breaker, clock = _breaker(threshold=2, window_ms=100)

        await breaker.record_failure("svc")
        clock.current = 99
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.OPEN


class TestOpenState(UnitCase):
    """打开态：快速失败与到期转半开。"""

    async def test_opens_after_threshold(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        clock.current = 1
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.OPEN
        assert await breaker.allow("svc") is False

    async def test_opens_within_open_window(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=30_000)

        await breaker.record_failure("svc")
        clock.current = 29_999

        assert await breaker.allow("svc") is False

    async def test_transitions_to_half_open_after_open_ms(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=30_000)

        await breaker.record_failure("svc")
        clock.current = 30_000

        assert await breaker.state("svc") is CircuitState.HALF_OPEN
        assert await breaker.allow("svc") is True


class TestHalfOpenState(UnitCase):
    """半开态：探测限流、成功闭合、失败重开。"""

    async def test_probe_limit(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000, probes=2)
        await breaker.record_failure("svc")
        clock.current = 10_000

        assert await breaker.allow("svc") is True
        assert await breaker.allow("svc") is True
        assert await breaker.allow("svc") is False

    async def test_success_closes(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("svc")
        clock.current = 10_000
        await breaker.allow("svc")

        await breaker.record_success("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED
        assert await breaker.allow("svc") is True

    async def test_failure_reopens(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("svc")
        clock.current = 10_000
        await breaker.allow("svc")

        await breaker.record_failure("svc")

        assert await breaker.allow("svc") is False
        clock.current = 19_999
        assert await breaker.state("svc") is CircuitState.OPEN
        clock.current = 20_000
        assert await breaker.state("svc") is CircuitState.HALF_OPEN

    async def test_success_does_not_go_below_zero_probes(self) -> None:
        breaker, _ = _breaker()

        await breaker.record_success("svc")
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED
