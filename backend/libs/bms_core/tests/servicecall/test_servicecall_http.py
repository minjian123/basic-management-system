"""服务间调用 httpx 实现（重试与熔断限流、出站身份、进程内直调）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError, RateLimitError, ServiceUnavailableError
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.oauth.base import OAuthToken
from bms_core.oauth.token import BaseServiceTokenIssuer, ServiceTokenSpec
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_core.servicecall import http as http_module
from bms_core.servicecall.base import (
    DEFAULT_BASE_URL_TEMPLATE,
    ServiceCallPolicy,
    ServiceRequest,
)
from bms_core.servicecall.http import HttpServiceClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2684)

_SERVICE = "platform"
"""请求目标服务（服务目录内登记启用）。"""

_DEPENDENCY = f"service:{_SERVICE}"


def _assert_error_data(error: BaseException, **expected: object) -> None:
    """断言异常随附数据（本模块的不可用异常随附内建 dict，不是基座集合）。"""
    raw = getattr(error, "data", None)
    assert isinstance(raw, dict)
    data = cast("dict[str, object]", raw)
    for key, value in expected.items():
        assert data.get(key) == value


def _slot(client: HttpServiceClient, name: str) -> Any:
    """读实现内部连接槽（惰性建连 / 关闭断言用）。"""
    return getattr(client, name)


class _Circuit(BaseCircuitBreaker):
    """熔断替身：记录放行 / 成功 / 失败，放行结果可控。"""

    auto_register = False

    def __init__(self, *, allow_result: bool = True) -> None:
        self.allow_result = allow_result
        self.allows: ConcurrentStableList[str] = ConcurrentStableList()
        self.successes: ConcurrentStableList[str] = ConcurrentStableList()
        self.failures: ConcurrentStableList[str] = ConcurrentStableList()

    async def allow(self, dependency: str) -> bool:
        self.allows.append(dependency)
        return self.allow_result

    async def record_success(self, dependency: str) -> None:
        self.successes.append(dependency)

    async def record_failure(self, dependency: str) -> None:
        self.failures.append(dependency)

    async def state(self, dependency: str) -> CircuitState:
        del dependency
        return CircuitState.CLOSED


class _Fallback(BaseFallbackPolicy):
    """降级替身：给定动作，或按「策略自身故障」抛。"""

    auto_register = False

    def __init__(self, *, action: FallbackAction = FallbackAction.RAISE, boom: bool = False) -> None:
        self.action = action
        self.boom = boom
        self.calls: ConcurrentStableList[tuple[str, BaseException | None]] = ConcurrentStableList()

    async def resolve(self, dependency: str, *, exc: BaseException | None = None) -> FallbackAction:
        self.calls.append((dependency, exc))
        if self.boom:
            raise RuntimeError("降级策略自身故障")
        return self.action


class _Limiter(BaseRateLimiter):
    """限流替身：记录 key / 规则，放行结果可控。"""

    auto_register = False

    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.keys: ConcurrentStableList[str] = ConcurrentStableList()
        self.rules: ConcurrentStableList[RateLimitRule] = ConcurrentStableList()

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        self.keys.append(key)
        self.rules.append(rule)
        return RateLimitDecision(allowed=self.allowed, limit=rule.limit, remaining=0, reset_after=1)


class _Issuer(BaseServiceTokenIssuer):
    """服务 JWT 签发替身：记录签发请求，回给定令牌。"""

    auto_register = False

    def __init__(self, *, access_token: str = "service-jwt") -> None:
        self.access_token = access_token
        self.specs: ConcurrentStableList[ServiceTokenSpec] = ConcurrentStableList()

    async def issue(self, spec: ServiceTokenSpec) -> OAuthToken:
        self.specs.append(spec)
        return OAuthToken(access_token=self.access_token)

    def jwks(self) -> ConcurrentStableDict[str, object]:
        raise NotImplementedError("用例不暴露 JWKS")

    def verify(self, token: str) -> Any:
        del token
        raise NotImplementedError("用例不验签")


@dataclass
class _Harness:
    """一次调用所需的客户端与全部替身。"""

    client: HttpServiceClient
    circuit: _Circuit
    fallback: _Fallback
    limiter: _Limiter
    requests: ConcurrentStableList[httpx.Request]


def _harness(
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    *,
    circuit: _Circuit | None = None,
    fallback: _Fallback | None = None,
    limiter: _Limiter | None = None,
    issuer: BaseServiceTokenIssuer | None = None,
    attach: bool = False,
    caller: str = "",
    template: str = DEFAULT_BASE_URL_TEMPLATE,
) -> _Harness:
    """装配客户端与替身；`handler` 为空即回 200 空体。"""
    requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
    breaker = circuit if circuit is not None else _Circuit()
    policy = fallback if fallback is not None else _Fallback()
    rate_limiter = limiter if limiter is not None else _Limiter()

    def _handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if handler is None:
            return httpx.Response(200, content=b"ok")
        return handler(request)

    client = HttpServiceClient(
        circuit_breaker=breaker,
        fallback_policy=policy,
        rate_limiter=rate_limiter,
        base_url_template=template,
        token_issuer=issuer,
        attach_service_token=attach,
        caller=caller,
        transport=httpx.MockTransport(_handle),
    )
    return _Harness(client=client, circuit=breaker, fallback=policy, limiter=rate_limiter, requests=requests)


def _request(
    *,
    method: str = "POST",
    path: str = "/api/v1/demo",
    query: ConcurrentStableFrozenDict[str, str] | None = None,
    headers: ConcurrentStableFrozenDict[str, str] | None = None,
    json_body: ConcurrentStableFrozenDict[str, object] | None = None,
    content: bytes | None = None,
    tenant_id: str | None = None,
    policy: ServiceCallPolicy | None = None,
    local: bool = False,
) -> ServiceRequest:
    """构造一次调用请求（只覆盖用例关心的字段）。"""
    return ServiceRequest(
        service=_SERVICE,
        method=method,
        path=path,
        query=query,
        headers=headers,
        json_body=json_body,
        content=content,
        tenant_id=tenant_id,
        policy=policy if policy is not None else ServiceCallPolicy(),
        local=local,
    )


def _asgi_app(hits: ConcurrentStableList[str], *, status: int = 201, body: bytes = b"local") -> Any:
    """造一个最小 ASGI 应用（记录路径与查询串）。"""

    async def _app(scope: Any, receive: Any, send: Any) -> None:
        del receive
        hits.append(f"{scope['path']}?{scope['query_string'].decode()}")
        await send({"type": "http.response.start", "status": status, "headers": [(b"x-local", b"1")]})
        await send({"type": "http.response.body", "body": body})

    return _app


async def _raising_app(scope: Any, receive: Any, send: Any) -> None:
    """直调链路故障：应用内抛传输异常。"""
    del scope, receive, send
    raise httpx.ConnectError("直调链路故障")


class TestSuccess(UnitCase):
    """成功路径：方法、地址、体、头与熔断记录。"""

    async def test_success_carries_method_url_body_and_headers(self) -> None:
        harness = _harness()
        policy = ServiceCallPolicy(timeout=2.5)

        response = await harness.client.call(
            _request(
                query=ConcurrentStableFrozenDict({"b": "2"}),
                headers=ConcurrentStableFrozenDict({"Authorization": "Bearer user", "X-Trace": "t-1"}),
                json_body=ConcurrentStableFrozenDict({"a": 1}),
                policy=policy,
            )
        )

        assert response.status_code == 200
        assert response.content == b"ok"
        assert len(harness.requests) == 1
        request = harness.requests[0]
        assert request.method == "POST"
        assert str(request.url) == f"http://{_SERVICE}:8000/api/v1/demo?b=2"
        # 入站授权头一律剥离（外部 token 不透传内部），其余头原样带走。
        assert request.headers.get("authorization") is None
        assert request.headers["x-trace"] == "t-1"
        assert json.loads(request.content) == {"a": 1}
        assert cast(dict[str, float], request.extensions["timeout"])["read"] == 2.5
        assert list(harness.circuit.allows) == [_DEPENDENCY]
        assert list(harness.circuit.successes) == [_DEPENDENCY]
        assert list(harness.circuit.failures) == []

    async def test_non_retry_status_is_returned_as_is(self) -> None:
        harness = _harness(lambda _request: httpx.Response(404, content=b"missing"))

        response = await harness.client.call(_request())

        assert response.status_code == 404
        assert len(harness.requests) == 1
        assert list(harness.circuit.successes) == [_DEPENDENCY]

    async def test_raw_content_and_empty_body(self) -> None:
        harness = _harness()

        await harness.client.call(_request(content=b"raw-bytes"))
        await harness.client.call(_request())

        assert harness.requests[0].content == b"raw-bytes"
        assert harness.requests[1].content == b""

    async def test_response_headers_are_frozen(self) -> None:
        harness = _harness(lambda _request: httpx.Response(200, content=b"x", headers={"x-trace": "t-9"}))

        response = await harness.client.call(_request())

        assert isinstance(response.headers, ConcurrentStableFrozenDict)
        assert response.headers.get("x-trace") == "t-9"


class TestRetry(UnitCase):
    """重试：可重试状态码 / 传输异常 / 耗尽。"""

    async def test_retryable_status_retries_with_exponential_backoff(self) -> None:
        delays: ConcurrentStableList[float] = ConcurrentStableList()

        async def _sleep(delay: float) -> None:
            delays.append(delay)

        self.monkeypatch.setattr(http_module, "asyncio", SimpleNamespace(sleep=_sleep))
        script: ConcurrentStableList[int] = ConcurrentStableList([503, 502, 200])

        def _handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(script.pop(0), content=b"ok")

        harness = _harness(_handler)

        response = await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=2, retry_backoff=0.5)))

        assert response.status_code == 200
        assert len(harness.requests) == 3
        # 指数退避：0.5 * 2^0、0.5 * 2^1（等待本身由替身记录，不真等）。
        assert list(delays) == [0.5, 1.0]
        assert list(harness.circuit.successes) == [_DEPENDENCY]
        assert list(harness.circuit.failures) == []

    async def test_retry_exhausted_marks_unavailable(self) -> None:
        harness = _harness(lambda _request: httpx.Response(503, content=b"busy"))

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=1, retry_backoff=0)))

        assert caught.value.code == 10007
        _assert_error_data(caught.value, reason="status", fallback="raise")
        assert len(harness.requests) == 2
        assert list(harness.circuit.failures) == [_DEPENDENCY]

    async def test_transport_error_retried_then_success(self) -> None:
        script: ConcurrentStableList[str] = ConcurrentStableList(["boom", "ok"])

        def _handler(request: httpx.Request) -> httpx.Response:
            if script.pop(0) == "boom":
                raise httpx.ConnectError("连不上", request=request)
            return httpx.Response(200, content=b"ok")

        harness = _harness(_handler)

        response = await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=1)))

        assert response.status_code == 200
        assert len(harness.requests) == 2

    async def test_transport_error_exhausted_marks_unavailable(self) -> None:
        def _handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("连不上", request=request)

        harness = _harness(_handler)

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=0)))

        _assert_error_data(caught.value, reason="transport")
        assert len(harness.circuit.failures) == 1
        # 触发降级的异常随降级策略入参传递（供按异常类型细分）。
        dependency, exc = harness.fallback.calls[0]
        assert dependency == _DEPENDENCY
        assert isinstance(exc, httpx.ConnectError)

    async def test_transport_error_without_circuit_does_not_record(self) -> None:
        def _handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("连不上", request=request)

        harness = _harness(_handler)

        with pytest.raises(ServiceUnavailableError):
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=0, circuit_breaker=False)))

        assert list(harness.circuit.allows) == []
        assert list(harness.circuit.failures) == []


class TestCircuit(UnitCase):
    """熔断放行与降级动作。"""

    async def test_open_circuit_fails_fast(self) -> None:
        def _handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("熔断断开时不应发出请求")

        harness = _harness(_handler, circuit=_Circuit(allow_result=False))

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request())

        _assert_error_data(caught.value, reason="circuit_open")
        assert list(harness.circuit.allows) == [_DEPENDENCY]
        assert list(harness.circuit.successes) == []
        assert list(harness.circuit.failures) == []

    async def test_success_without_circuit_does_not_record(self) -> None:
        harness = _harness()

        response = await harness.client.call(_request(policy=ServiceCallPolicy(circuit_breaker=False)))

        assert response.status_code == 200
        assert list(harness.circuit.allows) == []
        assert list(harness.circuit.successes) == []

    async def test_disabled_circuit_is_not_consulted(self) -> None:
        harness = _harness(lambda _request: httpx.Response(503))

        with pytest.raises(ServiceUnavailableError):
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=0, circuit_breaker=False)))

        assert list(harness.circuit.allows) == []
        assert list(harness.circuit.failures) == []

    async def test_fallback_action_is_reported(self) -> None:
        harness = _harness(
            lambda _request: httpx.Response(503),
            fallback=_Fallback(action=FallbackAction.DEFAULT),
        )

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=0)))

        _assert_error_data(caught.value, fallback="default", service=_SERVICE, dependency=_DEPENDENCY)

    async def test_fallback_failure_falls_back_to_raise(self) -> None:
        harness = _harness(lambda _request: httpx.Response(503), fallback=_Fallback(boom=True))

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request(policy=ServiceCallPolicy(max_retries=0)))

        # 降级策略自己坏了不能掩盖原始失败：动作回落 raise。
        _assert_error_data(caught.value, fallback="raise")


class TestRateLimit(UnitCase):
    """调用侧限流：显式 key、缺省 key、超限穿透。"""

    async def test_explicit_key_is_used(self) -> None:
        limiter = _Limiter()
        harness = _harness(limiter=limiter)

        await harness.client.call(
            _request(policy=ServiceCallPolicy(rate_limit=RateLimitRule(limit=3), rate_limit_key="bms:custom"))
        )

        assert list(limiter.keys) == ["bms:custom"]
        assert [rule.limit for rule in limiter.rules] == [3]

    async def test_default_key_is_derived_from_service(self) -> None:
        limiter = _Limiter()
        harness = _harness(limiter=limiter)

        await harness.client.call(_request(policy=ServiceCallPolicy(rate_limit=RateLimitRule(limit=5))))

        assert list(limiter.keys) == [f"bms:global:rate:service:{_SERVICE}"]

    async def test_exceeded_quota_does_not_send(self) -> None:
        harness = _harness(limiter=_Limiter(allowed=False))

        with pytest.raises(RateLimitError) as caught:
            await harness.client.call(_request(policy=ServiceCallPolicy(rate_limit=RateLimitRule(limit=1))))

        assert caught.value.code == 10005
        assert len(harness.requests) == 0


class TestOutboundIdentity(UnitCase):
    """出站身份：剥离入站授权头、按开关附自签服务 JWT。"""

    async def test_token_is_attached_when_enabled(self) -> None:
        issuer = _Issuer()
        harness = _harness(issuer=issuer, attach=True, caller=_SERVICE)
        policy = ServiceCallPolicy(scopes=ConcurrentStableFrozenList(["msg:publish"]))

        await harness.client.call(_request(tenant_id="t-1", policy=policy))

        assert harness.requests[0].headers["authorization"] == "Bearer service-jwt"
        spec = issuer.specs[0]
        assert spec.service == _SERVICE
        assert list(spec.scopes) == ["msg:publish"]
        assert spec.tenant_id == "t-1"

    async def test_token_is_not_attached_in_four_states(self) -> None:
        empty = _Issuer(access_token="")
        cases: ConcurrentStableList[tuple[BaseServiceTokenIssuer | None, bool, str]] = ConcurrentStableList(
            [
                (_Issuer(), False, _SERVICE),  # 开关关闭
                (None, True, _SERVICE),  # 无签发者
                (_Issuer(), True, ""),  # 无调用方
                (empty, True, _SERVICE),  # 签发结果为空令牌
            ]
        )
        for issuer, attach, caller in cases:
            harness = _harness(issuer=issuer, attach=attach, caller=caller)
            await harness.client.call(_request())
            assert harness.requests[0].headers.get("authorization") is None
        # 空令牌那一条仍会走到签发（只是不附头），证明不是提前短路。
        assert len(empty.specs) == 1


class TestLocalCall(UnitCase):
    """进程内直调：经本应用 ASGI 栈，不重试、不参与熔断。"""

    async def test_local_call_enters_asgi_stack(self) -> None:
        def _handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("直调不应发出网络请求")

        harness = _harness(_handler)
        hits: ConcurrentStableList[str] = ConcurrentStableList()
        harness.client.bind_local_app(_asgi_app(hits))

        response = await harness.client.call(
            _request(method="GET", path="/api/v1/ping", query=ConcurrentStableFrozenDict({"q": "1"}), local=True)
        )

        assert response.status_code == 201
        assert response.content == b"local"
        assert list(hits) == ["/api/v1/ping?q=1"]
        assert list(harness.circuit.allows) == []

    async def test_local_without_binding_goes_remote(self) -> None:
        harness = _harness()

        response = await harness.client.call(_request(local=True))

        assert response.status_code == 200
        assert len(harness.requests) == 1
        assert str(harness.requests[0].url) == f"http://{_SERVICE}:8000/api/v1/demo"

    async def test_rebinding_replaces_local_app(self) -> None:
        harness = _harness()
        first_hits: ConcurrentStableList[str] = ConcurrentStableList()
        second_hits: ConcurrentStableList[str] = ConcurrentStableList()

        harness.client.bind_local_app(_asgi_app(first_hits))
        await harness.client.call(_request(local=True))
        # 重登记后旧连接作废（旧连接绑的是旧应用，留着会把请求送错应用）。
        harness.client.bind_local_app(_asgi_app(second_hits, status=202))
        response = await harness.client.call(_request(local=True))

        assert response.status_code == 202
        assert (len(first_hits), len(second_hits)) == (1, 1)

    async def test_local_failure_maps_to_unavailable(self) -> None:
        harness = _harness()
        harness.client.bind_local_app(cast(Any, _raising_app))

        with pytest.raises(ServiceUnavailableError) as caught:
            await harness.client.call(_request(local=True))

        _assert_error_data(caught.value, reason="local")


class TestConnections(UnitCase):
    """惰性建连与关闭。"""

    async def test_client_is_created_lazily_and_reused(self) -> None:
        harness = _harness()

        assert _slot(harness.client, "_client") is None
        await harness.client.call(_request())
        client = _slot(harness.client, "_client")
        await harness.client.call(_request())

        assert client is not None
        assert _slot(harness.client, "_client") is client
        assert len(harness.requests) == 2

    async def test_local_client_is_reused_across_calls(self) -> None:
        harness = _harness()
        harness.client.bind_local_app(_asgi_app(ConcurrentStableList()))

        await harness.client.call(_request(local=True))
        client = _slot(harness.client, "_local_client")
        await harness.client.call(_request(local=True))

        assert client is not None
        assert _slot(harness.client, "_local_client") is client

    async def test_catalog_provider_view_is_used_for_addressing(self) -> None:
        """应用装配视图由 provider 提供：空视图即判目标未登记（不回落静态常量）。"""
        harness = _harness()
        harness.client.catalog_provider = lambda: ConcurrentStableList()

        with pytest.raises(ParamError, match="未登记或未启用"):
            await harness.client.call(_request())

    async def test_aclose_is_idempotent(self) -> None:
        harness = _harness()
        harness.client.bind_local_app(_asgi_app(ConcurrentStableList()))

        await harness.client.call(_request())
        await harness.client.call(_request(local=True))
        assert _slot(harness.client, "_client") is not None
        assert _slot(harness.client, "_local_client") is not None

        await harness.client.aclose()
        assert _slot(harness.client, "_client") is None
        assert _slot(harness.client, "_local_client") is None
        # 再关一次是空操作（回收器可能重复调用）。
        await harness.client.aclose()
