"""真实熔断器与降级策略（Kiwi 3661）：服务间调用接入真实策略的端到端行为。

为什么钉住：真实熔断打开时必须快速失败且不发起实际请求；失败动作必须按配置矩阵随错误数据回传；
策略自身异常不得掩盖原始失败，日志不得泄露异常消息原文或凭据。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from bms_core.circuit.base import CircuitState
from bms_core.circuit.in_process import CircuitBreakerPolicy, InProcessCircuitBreaker
from bms_core.circuit.null import NullCircuitBreaker
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.fallback.matrix import FallbackMatrixOptions, FallbackRule, MatrixFallbackPolicy
from bms_core.fallback.null import NullFallbackPolicy
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.servicecall import http as servicecall_http
from bms_core.servicecall.base import DEFAULT_BASE_URL_TEMPLATE, ServiceCallPolicy, ServiceRequest
from bms_core.servicecall.http import HttpServiceClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)

_SERVICE = "platform"
_DEPENDENCY = f"service:{_SERVICE}"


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


def _request(*, max_retries: int = 0, circuit_breaker: bool = True) -> ServiceRequest:
    """构造服务间调用请求。"""
    return ServiceRequest(
        service=_SERVICE,
        method="POST",
        path="/api/v1/demo",
        policy=ServiceCallPolicy(
            max_retries=max_retries,
            retry_backoff=0,
            circuit_breaker=circuit_breaker,
        ),
    )


def _client(
    handler: object,
    *,
    circuit: object | None = None,
    fallback: BaseFallbackPolicy | None = None,
) -> tuple[HttpServiceClient, ConcurrentStableList[httpx.Request]]:
    """装配带计数传输的客户端。"""
    requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

    def _handle(request: httpx.Request) -> httpx.Response:
        requests.add(request)
        return handler(request)  # type: ignore[operator]

    client = HttpServiceClient(
        circuit_breaker=circuit if circuit is not None else InProcessCircuitBreaker(),  # type: ignore[arg-type]
        fallback_policy=fallback if fallback is not None else NullFallbackPolicy(),
        rate_limiter=NullRateLimiter(),
        base_url_template=DEFAULT_BASE_URL_TEMPLATE,
        transport=httpx.MockTransport(_handle),
    )
    return client, requests


class TestServicecallResilience(UnitCase):
    """服务间调用真实熔断 / 降级矩阵接入。"""

    async def test_open_circuit_fails_fast_without_sending(self) -> None:
        clock = _RecordedClock()
        breaker = InProcessCircuitBreaker(
            policy=CircuitBreakerPolicy(failure_threshold=1, open_ms=30_000),
            clock=clock,
        )
        rules: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {
                _DEPENDENCY: FallbackRule(
                    action=FallbackAction.SKIP,
                    exceptions=ConcurrentStableFrozenDict({"ConnectError": FallbackAction.DEFAULT}),
                )
            }
        )
        fallback = MatrixFallbackPolicy(
            options=FallbackMatrixOptions(
                rules=ConcurrentStableFrozenDict({key: value for key, value in rules.items()})
            )
        )

        def _boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        client, requests = _client(_boom, circuit=breaker, fallback=fallback)

        with pytest.raises(ServiceUnavailableError) as first:
            await client.call(_request())
        assert _error_data(first.value)["reason"] == "transport"
        assert _error_data(first.value)["fallback"] == "default"
        assert _error_data(first.value)["dependency"] == _DEPENDENCY
        assert len(requests) == 1
        assert await breaker.state(_DEPENDENCY) is CircuitState.OPEN

        with pytest.raises(ServiceUnavailableError) as second:
            await client.call(_request())
        assert _error_data(second.value)["reason"] == "circuit_open"
        assert _error_data(second.value)["fallback"] == "skip"
        assert len(requests) == 1

    async def test_null_providers_rollback_behavior(self) -> None:
        def _boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        client, requests = _client(_boom, circuit=NullCircuitBreaker(), fallback=NullFallbackPolicy())
        with pytest.raises(ServiceUnavailableError) as caught:
            await client.call(_request())
        with pytest.raises(ServiceUnavailableError):
            await client.call(_request())

        assert _error_data(caught.value)["fallback"] == "raise"
        assert len(requests) == 2

    async def test_builtin_matrix_action_for_service_dependency_is_raise(self) -> None:
        def _response_503(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        client, _requests = _client(_response_503, fallback=MatrixFallbackPolicy())
        with pytest.raises(ServiceUnavailableError) as caught:
            await client.call(_request(max_retries=0))
        assert _error_data(caught.value)["fallback"] == "raise"

    async def test_boom_fallback_logs_redacted_and_raises(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(servicecall_http, "_LOGGER", logger)

        def _response_503(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(503)

        client, _requests = _client(_response_503, fallback=_BoomFallback())

        with pytest.raises(ServiceUnavailableError) as caught:
            await client.call(_request(max_retries=0))

        assert _error_data(caught.value)["fallback"] == "raise"
        events = logger.matching("fallback_policy_error")
        assert len(events) == 1
        assert events[0][0] == "warning"
        fields = events[0][1]
        assert dict(fields) == {"dependency": _DEPENDENCY, "error_type": "RuntimeError"}
        assert "secret-token-in-policy" not in logger.all_text()
