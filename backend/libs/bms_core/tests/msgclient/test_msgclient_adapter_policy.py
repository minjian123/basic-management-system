"""服务调用策略换算（Kiwi 2681）：预算、重试、熔断开关与缺省熔断器。

为什么这层要测：一份 `ServiceCallPolicy` 要被翻译成三样东西，换算散在调用点就会「这里减了 1000、
那里忘了」——而这类偏差只在跨通道对比时才暴露：

① 秒 / 毫秒换算只写一处：写两处必然有一处漏乘 1000（预算 30 秒变 30 毫秒，每次都超时）；
② 重试参数不从调用方透传倍数 / 封顶 / 抖动 → 同一进程里两套退避语义；
③ 熔断开关做成「实例级构造参数」→ 逐调用开关失效；做成「当成成功」→ 污染别人的失败计数；
④ 缺省熔断器直接沿用 `NullCircuitBreaker` → 开关打开但永不熔断（等于没有熔断）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.circuit.base import CircuitState
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.msgclient.adapter.policy import (
    PolicyCircuitBreaker,
    circuit_scope,
    deadline_ms_of,
    default_circuit,
    release_circuit,
    retry_policy_of,
)
from bms_core.msgclient.constants import RPC_RETRY_CAP_MS, RPC_RETRY_MULTIPLIER
from bms_core.msgclient.retry import JitterMode
from bms_core.servicecall.base import ServiceCallPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2681)


class _SpyCircuit:
    """内层熔断器替身：记录调用并按配置放行。"""

    def __init__(self, *, allow: bool = True, state: CircuitState = CircuitState.CLOSED) -> None:
        self._allow = allow
        self._state = state
        self.allows: ConcurrentStableList[str] = ConcurrentStableList()
        self.successes: ConcurrentStableList[str] = ConcurrentStableList()
        self.failures: ConcurrentStableList[str] = ConcurrentStableList()

    async def allow(self, dependency: str) -> bool:
        self.allows.append(dependency)
        return self._allow

    async def record_success(self, dependency: str) -> None:
        self.successes.append(dependency)

    async def record_failure(self, dependency: str) -> None:
        self.failures.append(dependency)

    async def state(self, dependency: str) -> CircuitState:
        del dependency
        return self._state


class TestBudgetAndRetry(UnitCase):
    """预算与重试的字段换算。"""

    def test_deadline_is_converted_to_milliseconds(self) -> None:
        assert deadline_ms_of(ServiceCallPolicy(timeout=1.5)) == 1_500
        assert deadline_ms_of(ServiceCallPolicy(timeout=0.25)) == 250

    def test_retry_policy_maps_field_by_field(self) -> None:
        policy = retry_policy_of(ServiceCallPolicy(max_retries=3, retry_backoff=0.2))

        assert policy.max_retries == 3
        # 秒 → 毫秒；倍数 / 封顶 / 抖动取协议缺省（不由调用方配，避免两套退避语义）。
        assert policy.base_ms == 200
        assert (policy.multiplier, policy.cap_ms) == (RPC_RETRY_MULTIPLIER, RPC_RETRY_CAP_MS)
        assert policy.jitter is JitterMode.FULL
        # 打开自动幂等键：否则无键调用在首个可重试错误处被判「非幂等禁止重试」。
        assert policy.auto_idempotency_key is True


class TestCircuitProxy(UnitCase):
    """策略代理：开关关闭即完全不参与。"""

    async def test_disabled_circuit_always_allows(self) -> None:
        inner = _SpyCircuit(allow=False)
        breaker = PolicyCircuitBreaker(inner)  # type: ignore[arg-type]
        token = circuit_scope(ServiceCallPolicy(circuit_breaker=False))
        try:
            assert await breaker.allow("service:platform") is True
        finally:
            release_circuit(token)

        # 关闭语义是「完全不参与」：连问都不问内层。
        assert inner.allows == []

    async def test_disabled_circuit_records_nothing(self) -> None:
        inner = _SpyCircuit()
        breaker = PolicyCircuitBreaker(inner)  # type: ignore[arg-type]
        token = circuit_scope(ServiceCallPolicy(circuit_breaker=False))
        try:
            await breaker.record_success("dep")
            await breaker.record_failure("dep")
        finally:
            release_circuit(token)

        assert (inner.successes, inner.failures) == ([], [])

    async def test_enabled_circuit_delegates(self) -> None:
        inner = _SpyCircuit(allow=False)
        breaker = PolicyCircuitBreaker(inner)  # type: ignore[arg-type]

        assert await breaker.allow("dep") is False
        await breaker.record_success("dep")
        await breaker.record_failure("dep")

        assert (inner.allows, inner.successes, inner.failures) == (["dep"], ["dep"], ["dep"])

    async def test_state_always_reads_inner(self) -> None:
        inner = _SpyCircuit(state=CircuitState.OPEN)
        breaker = PolicyCircuitBreaker(inner)  # type: ignore[arg-type]
        token = circuit_scope(ServiceCallPolicy(circuit_breaker=False))
        try:
            assert await breaker.state("dep") is CircuitState.OPEN
        finally:
            release_circuit(token)

    async def test_scope_is_nested_safe(self) -> None:
        inner = _SpyCircuit()
        breaker = PolicyCircuitBreaker(inner)  # type: ignore[arg-type]

        outer = circuit_scope(ServiceCallPolicy(circuit_breaker=True))
        try:
            inner_token = circuit_scope(ServiceCallPolicy(circuit_breaker=False))
            try:
                assert await breaker.allow("dep") is True
            finally:
                release_circuit(inner_token)
            # 内层退出后恢复外层取值（默认开）→ 重新询问内层。
            assert await breaker.allow("dep") is True
        finally:
            release_circuit(outer)

        assert inner.allows == ["dep"]


class TestDefaultCircuit(UnitCase):
    """缺省熔断器：三态实现 + 策略代理。"""

    async def test_default_is_closed_and_allows(self) -> None:
        breaker = default_circuit()

        assert isinstance(breaker, PolicyCircuitBreaker)
        assert await breaker.allow("service:platform") is True
        assert await breaker.state("service:platform") is CircuitState.CLOSED
