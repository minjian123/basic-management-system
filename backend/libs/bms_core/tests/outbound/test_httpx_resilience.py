"""真实熔断器与降级策略（Kiwi 3661）：出站 HTTP 客户端接入真实熔断 / 降级策略。

为什么钉住：出站调用在熔断打开时必须快速失败且不发起实际请求；传输失败时返回降级动作但不把失败
伪装成成功；5xx 维持既有「原样返回响应并记录失败」行为；降级策略自身异常不得掩盖原始错误且日志脱敏。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from bms_core.circuit.base import CircuitState
from bms_core.circuit.in_process import CircuitBreakerPolicy, InProcessCircuitBreaker
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.fallback.matrix import FallbackMatrixOptions, FallbackRule, MatrixFallbackPolicy
from bms_core.fallback.null import NullFallbackPolicy
from bms_core.outbound import httpx_client as outbound_module
from bms_core.outbound.httpx_client import EXTERNAL_API_DEPENDENCY, HttpxHttpClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)


class _RecordedClock:
    """可控单调毫秒时钟。"""

    def __init__(self) -> None:
        self.now = 0

    def now_ms(self) -> int:
        """当前毫秒。"""
        return self.now


class _RecordingLogger:
    """记录型日志门面替身（收集 warning / info 事件与字段）。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        """记录 info。"""
        self.events.add(("info", event, ConcurrentStableDict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning。"""
        self.events.add(("warning", event, ConcurrentStableDict(fields)))

    def matching(self, event: str) -> ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]]:
        """按事件名取（级别, 字段）。"""
        return ConcurrentStableList((level, fields) for level, name, fields in self.events if name == event)

    def all_text(self) -> str:
        """拼出全部事件文本（脱敏断言用）。"""
        pieces: ConcurrentStableList[str] = ConcurrentStableList()
        for level, name, fields in self.events:
            pieces.add(f"{level}:{name}")
            for key, value in fields.items():
                pieces.add(f"{key}={value}")
        return " ".join(pieces)


class _BoomFallback(BaseFallbackPolicy):
    """降级策略替身：恒抛带敏感原文的异常。"""

    auto_register = False

    async def resolve(self, dependency: str, *, exc: BaseException | None = None) -> FallbackAction:
        """模拟策略自身故障。"""
        del dependency, exc
        raise RuntimeError("secret-token-in-policy")


def _error_data(error: BaseException) -> ConcurrentStableDict[str, object]:
    """取异常随附数据（归一为插入序并发集合便于读取）。"""
    raw = getattr(error, "data", None)
    assert isinstance(raw, dict)
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict(cast("Any", raw))
    return data


class TestOutboundResilience(UnitCase):
    """出站 HTTP 客户端真实熔断 / 降级与回退。"""

    async def test_circuit_open_fails_fast_without_sending(self) -> None:
        clock = _RecordedClock()
        breaker = InProcessCircuitBreaker(
            policy=CircuitBreakerPolicy(failure_threshold=1, open_ms=30_000),
            clock=clock,
        )
        fallback = MatrixFallbackPolicy()
        sent: ConcurrentStableList[str] = ConcurrentStableList()

        def _503(request: httpx.Request) -> httpx.Response:
            sent.add(str(request.url))
            return httpx.Response(503, content=b"busy")

        client = HttpxHttpClient(
            circuit_breaker=breaker,
            fallback_policy=fallback,
            transport=httpx.MockTransport(_503),
        )
        try:
            first = await client.request("GET", "https://example.test/hook")
            assert first.status_code == 503
            assert await breaker.state(EXTERNAL_API_DEPENDENCY) is CircuitState.OPEN

            with pytest.raises(ServiceUnavailableError, match="出站请求熔断") as caught:
                await client.request("POST", "https://example.test/hook")
            data = _error_data(caught.value)
            assert data.get("dependency") == EXTERNAL_API_DEPENDENCY
            assert data.get("reason") == "circuit_open"
            assert data.get("fallback") == "raise"
            assert len(sent) == 1
        finally:
            await client.aclose()

    async def test_transport_failure_returns_fallback_action(self) -> None:
        rules: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {EXTERNAL_API_DEPENDENCY: FallbackRule(action=FallbackAction.RAISE)}
        )
        fallback = MatrixFallbackPolicy(
            options=FallbackMatrixOptions(
                rules=ConcurrentStableFrozenDict({key: value for key, value in rules.items()})
            )
        )
        breaker = InProcessCircuitBreaker(policy=CircuitBreakerPolicy(failure_threshold=2))
        sent: ConcurrentStableList[str] = ConcurrentStableList()

        def _boom(request: httpx.Request) -> httpx.Response:
            sent.add(str(request.url))
            raise httpx.ConnectError("down", request=request)

        client = HttpxHttpClient(
            circuit_breaker=breaker,
            fallback_policy=fallback,
            transport=httpx.MockTransport(_boom),
        )
        try:
            with pytest.raises(ServiceUnavailableError, match="出站请求失败") as caught:
                await client.request("GET", "https://example.test/hook")
            data = _error_data(caught.value)
            assert data.get("dependency") == EXTERNAL_API_DEPENDENCY
            assert data.get("reason") == "transport"
            assert data.get("fallback") == "raise"
            assert len(sent) == 1
            assert await breaker.state(EXTERNAL_API_DEPENDENCY) is CircuitState.CLOSED
        finally:
            await client.aclose()

    async def test_null_fallback_and_4xx_success_branch(self) -> None:
        breaker = InProcessCircuitBreaker(policy=CircuitBreakerPolicy(failure_threshold=1))
        client = HttpxHttpClient(
            circuit_breaker=breaker,
            fallback_policy=NullFallbackPolicy(),
            transport=httpx.MockTransport(lambda _request: httpx.Response(404, content=b"missing")),
        )
        try:
            response = await client.request("GET", "https://example.test/hook")
            assert response.status_code == 404
            assert await breaker.state(EXTERNAL_API_DEPENDENCY) is CircuitState.CLOSED

            await breaker.record_failure(EXTERNAL_API_DEPENDENCY)
            with pytest.raises(ServiceUnavailableError) as caught:
                await client.request("GET", "https://example.test/hook")
            assert _error_data(caught.value).get("fallback") == "raise"
        finally:
            await client.aclose()

    async def test_boom_fallback_logs_redacted_and_raises(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(outbound_module, "_LOGGER", logger)
        breaker = InProcessCircuitBreaker(policy=CircuitBreakerPolicy(failure_threshold=1))
        await breaker.record_failure(EXTERNAL_API_DEPENDENCY)
        client = HttpxHttpClient(
            circuit_breaker=breaker,
            fallback_policy=_BoomFallback(),
            transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
        )
        try:
            with pytest.raises(ServiceUnavailableError) as caught:
                await client.request("GET", "https://example.test/hook")
        finally:
            await client.aclose()

        assert _error_data(caught.value).get("fallback") == "raise"
        events = logger.matching("fallback_policy_error")
        assert len(events) == 1
        assert events[0][0] == "warning"
        assert dict(events[0][1]) == {"dependency": EXTERNAL_API_DEPENDENCY, "error_type": "RuntimeError"}
        assert "secret-token-in-policy" not in logger.all_text()
