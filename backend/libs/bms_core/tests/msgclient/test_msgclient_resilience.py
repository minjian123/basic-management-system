"""真实熔断器与降级策略（Kiwi 3661）：消息协议熔断兼容复用与装配工厂配置切换。

为什么钉住：`msgclient` 既有 `CircuitPolicy`（毫秒口径）与测试必须保持可用；服务化装配必须解析
`[circuit_breaker]` 配置并保留 `PolicyCircuitBreaker` 逐调用开关；配置 `provider = "null"` 可回退占位。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.circuit.null import NullCircuitBreaker
from bms_core.core.assembly import MsgServiceClientFactory
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.msgclient.adapter.policy import PolicyCircuitBreaker
from bms_core.msgclient.circuit import InProcessCircuitBreaker, rpc_dependency
from bms_core.msgclient.retry import CircuitPolicy
from bms_core.oauth.null import NullServiceTokenIssuer
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)


class _FakeClock:
    """可控单调毫秒时钟。"""

    def __init__(self) -> None:
        self.now = 0

    def now_ms(self) -> int:
        """取当前毫秒。"""
        return self.now

    async def sleep_ms(self, ms: int) -> None:
        """推进时钟。"""
        self.now += ms


class TestMsgClientCircuitCompat(UnitCase):
    """msgclient 熔断兼容层：既有 CircuitPolicy 毫秒口径与导出。"""

    async def test_rpc_dependency_and_compat_policy(self) -> None:
        clock = _FakeClock()
        breaker = InProcessCircuitBreaker(
            policy=CircuitPolicy(
                failure_threshold=2,
                window_ms=100,
                open_ms=1_000,
                half_open_max_calls=1,
            ),
            clock=clock,
        )

        assert rpc_dependency("demo") == "service:demo"
        assert breaker.plugin_name == ""
        assert await breaker.allow("service:demo") is True
        await breaker.record_failure("service:demo")
        clock.now = 50
        await breaker.record_failure("service:demo")
        assert await breaker.state("service:demo") is CircuitState.OPEN
        assert await breaker.allow("service:demo") is False

        clock.now = 1_050
        assert await breaker.allow("service:demo") is True
        await breaker.record_success("service:demo")
        assert await breaker.state("service:demo") is CircuitState.CLOSED


class TestMsgServiceClientFactoryCircuit(UnitCase):
    """装配工厂按 `[circuit_breaker].provider` 解析并包装熔断器。"""

    def _create_client(self, settings: Settings, *, inner: BaseCircuitBreaker) -> tuple[object, Any]:
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            if plugin_key == "circuit_breaker":
                return inner
            if plugin_key == "rate_limiter":
                return NullRateLimiter()
            return NullServiceTokenIssuer()

        import bms_core.core.assembly as assembly_module

        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _resolve)
        client = MsgServiceClientFactory(settings).create()
        return client, recorded

    def test_factory_resolves_configured_circuit_breaker(self) -> None:
        settings = Settings()
        real = InProcessCircuitBreaker(policy=CircuitPolicy(failure_threshold=2))
        client, recorded = self._create_client(settings, inner=real)

        assert (
            any(
                item == ("circuit_breaker", settings.circuit_breaker.provider, BaseCircuitBreaker.contract_version)
                for item in recorded
            )
            is True
        )
        rpc_circuit = cast("Any", client)._rpc._circuit
        assert isinstance(rpc_circuit, PolicyCircuitBreaker)
        assert cast("Any", rpc_circuit)._inner is real

    def test_factory_supports_null_circuit_provider(self) -> None:
        base = Settings()
        null_section = base.circuit_breaker.model_copy(update={"provider": "null"})
        settings = base.model_copy(update={"circuit_breaker": null_section})
        null_breaker = NullCircuitBreaker()
        client, recorded = self._create_client(settings, inner=null_breaker)

        assert any(item[0] == "circuit_breaker" and item[1] == "null" for item in recorded) is True
        rpc_circuit = cast("Any", client)._rpc._circuit
        assert isinstance(rpc_circuit, PolicyCircuitBreaker)
        assert cast("Any", rpc_circuit)._inner is null_breaker
