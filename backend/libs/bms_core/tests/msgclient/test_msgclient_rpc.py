"""RPC 客户端一元调用（Kiwi 2670）：预算、重试与分类、实例租约、错误帧映射。

为什么这层要测：客户端最终把「一次远程调用」压成一个异常或一个结果，压错的表现全是线上才看得见的：

① `retryable` / `layer` / `category` 客户端自己再判一遍 → 与服务端 `classify()` 逐渐漂移，
   「为什么这个错客户端说可重试、服务端说不可重试」变成常驻 bug；
② 结果未知（超时 / 读体中断）也换实例重放 → 一个已提交的写调用被执行两次；
③ 重试丢幂等键 / 丢调用链预算 → A→B→C 各重试 2 次，凑成 8 次；
④ 打开失败不还租约 → 在途计数泄漏，实例被自己的计数永久摘除；
⑤ 404 / 429 / 413 一律当「业务错」→ 限流不重试、参数超限却重试。

实现取向：选择器与传输层都用**脚本替身**（脚本按顺序给出响应或异常），时钟注入虚拟时钟，
退避不真等；这样「第几次尝试给了什么、租约怎么反馈的」全部可断言，且没有 sleep。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pytest

from bms_core.circuit.base import CircuitState
from bms_core.circuit.null import NullCircuitBreaker
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.msgclient.constants import (
    RPC_CLIENT_TIMEOUT_SLACK_MS,
    RPC_DEADLINE_EXCEEDED_CODE,
    RPC_DEADLINE_HEADER,
    RPC_TENANT_HEADER,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.frame import FrameFlags, FrameType, decode_frame, encode_frame
from bms_core.msgclient.instances import InstanceLease, InstanceOutcome, InstanceUnavailable
from bms_core.msgclient.retry import JitterMode, RetryPolicy
from bms_core.msgclient.rpc import (
    InstanceUnavailableError,
    RpcCallError,
    RpcCallTimeoutError,
    RpcClient,
    _error_of,
    _int_of,
    _reply_of,
    _request_header,
    error_of_frame,
    frame_headers,
)
from bms_core.msgclient.stream import RpcStream
from bms_core.msgclient.transport import (
    PHASE_CONNECT,
    PHASE_READ_BODY,
    H2Transport,
    RpcHttpRequest,
    RpcHttpResponse,
    RpcTransportClosedError,
    RpcTransportError,
    RpcTransportProtocolError,
    RpcTransportTimeoutError,
    TransportStats,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2670)

_OK = b"pong"


def _ok(
    payload: bytes = _OK,
    *,
    headers: ConcurrentStableDict[str, Any] | None = None,
    status: int = 200,
) -> RpcHttpResponse:
    """造一个 200 的结果帧响应。"""
    header: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    header.set("request_id", "r-1")
    if headers is not None:
        header.set("headers", dict(headers.items()))
    body = encode_frame(frame_type=int(FrameType.RPC), flags=FrameFlags.RESPONSE, header=header, payload=payload)
    return RpcHttpResponse(status=status, headers=(), body=body, stream_id=1)


def _status(status: int, *, headers: ConcurrentStableList[tuple[str, str]] | None = None) -> RpcHttpResponse:
    """造一个非 200 响应（体不是帧：状态码在传输层就被判掉，不该再去解帧）。"""
    pairs = () if headers is None else tuple(headers)
    return RpcHttpResponse(status=status, headers=pairs, body=b"", stream_id=1)


def _error_frame(**fields: Any) -> bytes:
    """造一个错误帧。"""
    return encode_frame(frame_type=int(FrameType.ERROR), flags=0, header=dict(fields))


class _Clock:
    """时钟替身：`sleep_ms` 只推进虚拟时刻并记录序列（退避不真等）。"""

    def __init__(self, now_ms: int = 0) -> None:
        self.now_ms_value = now_ms
        self.sleeps: ConcurrentStableList[int] = ConcurrentStableList()

    def now_ms(self) -> int:
        return self.now_ms_value

    async def sleep_ms(self, ms: int) -> None:
        self.sleeps.append(ms)
        self.now_ms_value += ms


class _Jitter:
    """抖动源替身：恒返回下界（退避值因此完全可断言）。"""

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[tuple[int, int]] = ConcurrentStableList()

    def uniform(self, low: int, high: int) -> int:
        self.calls.append((low, high))
        return low


@dataclass(frozen=True)
class _Acquire:
    """一次取实例的入参（排除集 + 指定实例）。"""

    excluded: ConcurrentStableFrozenList[str]
    preferred: str | None


class _Selector:
    """选择器替身：按脚本发租约，并记录「谁被排除 / 指定了谁 / 反馈了什么」。"""

    def __init__(self, *origins: str) -> None:
        self._origins = ConcurrentStableList(origins)
        self.acquires: ConcurrentStableList[_Acquire] = ConcurrentStableList()
        self.releases: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.reports: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.unavailable: InstanceUnavailable | None = None
        self.probe = False

    def acquire(self, service: str, *, exclude: Iterable[str] = (), preferred: str | None = None) -> InstanceLease:
        del service
        excluded = ConcurrentStableFrozenList(exclude)
        self.acquires.append(_Acquire(excluded=excluded, preferred=preferred))
        if self.unavailable is not None:
            raise self.unavailable
        origin = preferred if preferred is not None else next(item for item in self._origins if item not in excluded)
        return InstanceLease(pool_key="pool", origin=origin, revision=0, probe=self.probe)

    def release(self, lease: InstanceLease, outcome: InstanceOutcome | None = None) -> None:
        self.releases.append((lease.origin, outcome))

    def report(self, lease: InstanceLease, outcome: InstanceOutcome) -> None:
        self.reports.append((lease.origin, outcome))


class _Transport:
    """传输替身：按脚本依次回响应或抛异常；流式出口给一个惰性句柄所需的空壳。"""

    def __init__(self, *script: RpcHttpResponse | BaseException) -> None:
        self.script: ConcurrentStableList[RpcHttpResponse | BaseException] = ConcurrentStableList(script)
        self.requests: ConcurrentStableList[RpcHttpRequest] = ConcurrentStableList()
        self.closed = False

    async def send(self, request: RpcHttpRequest) -> RpcHttpResponse:
        self.requests.append(request)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def open_stream(self, request: RpcHttpRequest) -> Any:
        raise AssertionError("本文件的用例不打开流")

    async def aclose(self) -> None:
        self.closed = True

    def stats(self) -> TransportStats:
        return TransportStats(connections=0, open_streams=0)


class _Circuit:
    """熔断替身：可配放行与否，并记录反馈（MRO 上不继承真实现，避免装配期插件登记）。"""

    def __init__(self, *, allow: bool = True) -> None:
        self._allow = allow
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
        return CircuitState.CLOSED


def _client(
    selector: _Selector,
    *,
    transport: _Transport | None = None,
    clock: _Clock | None = None,
    circuit: _Circuit | NullCircuitBreaker | None = None,
    policy: RetryPolicy | None = None,
    tenant: str | None = None,
    deadline_ms: int | None = None,
) -> RpcClient:
    """造客户端（缺省全部用确定性替身）。"""
    return RpcClient(
        selector,  # type: ignore[arg-type]
        tenant=tenant,
        deadline_ms=deadline_ms,
        transport=transport if transport is not None else _Transport(),
        retry_policy=policy if policy is not None else RetryPolicy(max_retries=1, jitter=JitterMode.NONE),
        circuit=circuit if circuit is not None else NullCircuitBreaker(),
        clock=clock if clock is not None else _Clock(),
        jitter=_Jitter(),
    )


def _single_retry() -> RetryPolicy:
    """一次重试、无抖动的策略（退避值 = 基数）。"""
    return RetryPolicy(max_retries=1, base_ms=100, multiplier=2, cap_ms=1000, jitter=JitterMode.NONE)


class TestErrorValues(UnitCase):
    """三个对外错误的值语义（服务端判定照搬，客户端不自行分类）。"""

    def test_call_error_carries_server_verdict(self) -> None:
        error = RpcCallError(
            350005,
            "限流",
            retryable=True,
            layer="business",
            category=ErrorCategory.TRANSIENT,
            retry_after_ms=250,
            attempts=2,
            backoff_ms=(100,),
        )

        assert (error.code, error.message) == (350005, "限流")
        assert (error.retryable, error.layer, error.category) == (True, "business", ErrorCategory.TRANSIENT)
        assert (error.retry_after_ms, error.attempts, error.backoff_ms) == (250, 2, (100,))

    def test_timeout_error_is_business_unknown(self) -> None:
        error = RpcCallTimeoutError("超了", budget_ms=900)

        # 超时对调用方恒是「结果未知」：既不代表没生效、也不代表失败，因此不可重试。
        assert error.code == int(RPC_DEADLINE_EXCEEDED_CODE)
        assert (error.retryable, error.layer) == (False, "business")
        assert error.category is ErrorCategory.UNKNOWN
        assert error.outcome == "unknown"
        assert error.budget_ms == 900

    def test_instance_unavailable_is_retryable_transport(self) -> None:
        error = InstanceUnavailableError(pool_key="msg", reason="all_evicted")

        assert (error.code, error.retryable, error.layer) == (0, True, "transport")
        assert error.category is ErrorCategory.TRANSIENT
        assert (error.pool_key, error.reason) == ("msg", "all_evicted")


class TestHttpStatusMapping(UnitCase):
    """非 200 响应的映射（只映射有明确含义的两个码）。"""

    def test_too_many_requests_keeps_retry_after(self) -> None:
        error = _error_of(_status(429, headers=ConcurrentStableList([("retry-after", "2")])))

        assert error.code == 350005
        assert error.retryable is True
        assert error.retry_after_ms == 2000

    def test_payload_too_large_is_param_error(self) -> None:
        error = _error_of(_status(413))

        assert error.code == 350006
        assert (error.retryable, error.layer) == (False, "transport")
        assert error.category is ErrorCategory.PARAM_ERROR

    def test_other_status_falls_back_to_zero(self) -> None:
        error = _error_of(_status(503))

        assert error.code == 0
        assert error.retryable is False
        assert error.layer == "transport"


class TestErrorFrameMapping(UnitCase):
    """错误帧 → 调用错误（一元与流式共用一份判定）。"""

    def test_deadline_code_becomes_timeout_error(self) -> None:
        with pytest.raises(RpcCallTimeoutError) as caught:
            error_of_frame({"code": int(RPC_DEADLINE_EXCEEDED_CODE), "message": "预算耗尽"}, budget_ms=500)

        assert caught.value.budget_ms == 500
        assert caught.value.message == "预算耗尽"

    def test_deadline_code_without_message_uses_default(self) -> None:
        with pytest.raises(RpcCallTimeoutError) as caught:
            error_of_frame({"code": int(RPC_DEADLINE_EXCEEDED_CODE)})

        assert caught.value.message == "RPC 预算耗尽"

    def test_unknown_category_falls_back_to_server_bug(self) -> None:
        error = error_of_frame({"code": 350001, "message": "坏了", "category": "no_such_category"})

        assert error.category is ErrorCategory.SERVER_BUG
        assert error.retryable is False

    def test_known_category_and_retry_after_are_copied(self) -> None:
        error = error_of_frame(
            {
                "code": 350005,
                "message": "限流",
                "retryable": True,
                "layer": "business",
                "category": "transient",
                "retry_after_ms": 400,
            }
        )

        assert (error.category, error.retryable, error.layer) == (ErrorCategory.TRANSIENT, True, "business")
        assert error.retry_after_ms == 400

    def test_non_integer_retry_after_is_dropped(self) -> None:
        error = error_of_frame({"code": 1, "retry_after_ms": "soon"})

        assert error.retry_after_ms is None
        assert error.layer == "system"
        assert error.message == ""

    def test_non_integer_code_becomes_zero(self) -> None:
        assert error_of_frame({"code": "350001"}).code == 0


class TestReplyParsing(UnitCase):
    """结果帧解析。"""

    def test_result_frame_yields_payload_and_headers(self) -> None:
        reply = _reply_of(_ok(b"data", headers=ConcurrentStableDict({"k": "v"})).body)

        assert reply.payload == b"data"
        assert reply.headers == {"k": "v"}

    def test_error_frame_is_raised(self) -> None:
        with pytest.raises(RpcCallError) as caught:
            _reply_of(_error_frame(code=350001, message="坏了", layer="business"))

        assert caught.value.code == 350001

    def test_non_frame_body_is_protocol_error(self) -> None:
        with pytest.raises(RpcCallError) as caught:
            _reply_of(b"definitely-not-a-frame")

        assert caught.value.layer == "protocol"

    def test_wrong_frame_type_is_protocol_error(self) -> None:
        body = encode_frame(frame_type=int(FrameType.PUBLISH), flags=FrameFlags.RESPONSE, header={}, payload=b"x")

        with pytest.raises(RpcCallError) as caught:
            _reply_of(body)

        assert caught.value.layer == "protocol"
        assert str(caught.value.message).startswith("响应帧类型不符")

    def test_missing_response_flag_is_protocol_error(self) -> None:
        body = encode_frame(frame_type=int(FrameType.RPC), flags=0, header={}, payload=b"x")

        with pytest.raises(RpcCallError) as caught:
            _reply_of(body)

        assert caught.value.layer == "protocol"


class TestSmallHelpers(UnitCase):
    """码值与结果头的小工具（错误路径不该再抛错）。"""

    def test_int_of(self) -> None:
        assert _int_of(7) == 7
        assert _int_of("7") == 0
        assert _int_of(None) == 0

    def test_frame_headers_keeps_only_string_pairs(self) -> None:
        headers = frame_headers({"a": "1", "b": 2, 3: "x"})

        assert headers == {"a": "1"}

    def test_frame_headers_of_non_mapping_is_empty(self) -> None:
        assert frame_headers(("a", "1")) == {}
        assert frame_headers(None) == {}


class TestRequestAssembly(UnitCase):
    """请求帧与 HTTP 请求的组装（一元与流式共用一份）。"""

    def test_header_keeps_only_given_optionals(self) -> None:
        header = _request_header(
            request_id="r-1",
            service="demo",
            method="echo",
            headers=None,
            trace_id=None,
            caller=None,
            deadline_ms=1000,
        )

        assert header["request_id"] == "r-1"
        assert header[RPC_DEADLINE_HEADER] == 1000
        assert "headers" not in header
        assert "trace_id" not in header
        assert "caller" not in header
        assert "idempotency_key" not in header
        assert "retry_budget" not in header

    def test_header_carries_optionals_when_given(self) -> None:
        header = _request_header(
            request_id="r-1",
            service="demo",
            method="echo",
            headers={"k": "v"},
            trace_id="t-1",
            caller="svc-a",
            deadline_ms=1000,
            idempotency_key="idem-1",
            retry_budget=2,
        )

        assert header["headers"] == {"k": "v"}
        assert (header["trace_id"], header["caller"]) == ("t-1", "svc-a")
        assert (header["idempotency_key"], header["retry_budget"]) == ("idem-1", 2)

    def test_http_request_without_tenant_has_no_tenant_header(self) -> None:
        client = _client(_Selector("http://a"))

        request = client._http_request(
            origin="http://a",
            request_id="r-1",
            service="demo",
            method="echo",
            payload=b"",
            headers=None,
            trace_id=None,
            caller=None,
            budget=1000,
            tenant=None,
            suffix="",
        )

        assert request.target == "/rpc/demo/echo"
        assert [name for name, _ in request.headers] == ["content-type"]
        # 一元超时 = 预算 + 余量：余量是「预算到点后还愿意多等一会儿」的窗口。
        assert request.timeout_ms == 1000 + RPC_CLIENT_TIMEOUT_SLACK_MS
        assert request.trace is not None
        assert (request.trace.request_id, request.trace.service, request.trace.method) == ("r-1", "demo", "echo")

    def test_http_request_tenant_defaults_and_override(self) -> None:
        client = _client(_Selector("http://a"), tenant="t-default")

        default = client._http_request(
            origin="http://a",
            request_id="r-1",
            service="demo",
            method="echo",
            payload=b"",
            headers=None,
            trace_id=None,
            caller=None,
            budget=1000,
            tenant=None,
            suffix="/stream",
        )
        override = client._http_request(
            origin="http://a",
            request_id="r-1",
            service="demo",
            method="echo",
            payload=b"",
            headers=None,
            trace_id=None,
            caller=None,
            budget=1000,
            tenant="t-other",
            suffix="/stream",
        )

        assert (RPC_TENANT_HEADER, "t-default") in default.headers
        assert (RPC_TENANT_HEADER, "t-other") in override.headers
        assert default.target == "/rpc/demo/echo/stream"


class TestCallSuccess(UnitCase):
    """成功路径：组帧、租约、熔断反馈、幂等键。"""

    async def test_returns_reply_and_reports_success(self) -> None:
        selector = _Selector("http://a")
        circuit = _Circuit()
        transport = _Transport(_ok(b"data", headers=ConcurrentStableDict({"k": "v"})))
        client = _client(selector, transport=transport, circuit=circuit)

        reply = await client.call("demo", "echo", b"x")

        assert (reply.payload, reply.headers) == (b"data", {"k": "v"})
        assert transport.requests[0].target == "/rpc/demo/echo"
        assert selector.releases == [("http://a", InstanceOutcome.SUCCESS)]
        assert circuit.successes == circuit.allows

    async def test_auto_idempotency_key_is_generated(self) -> None:
        selector = _Selector("http://a")
        transport = _Transport(_ok())
        client = _client(selector, transport=transport)

        await client.call("demo", "echo", b"")

        frame = decode_frame(transport.requests[0].body)
        assert isinstance(frame.header.get("idempotency_key"), str)

    async def test_explicit_idempotency_key_is_kept(self) -> None:
        selector = _Selector("http://a")
        transport = _Transport(_ok())

        await _client(selector, transport=transport).call("demo", "echo", b"", idempotency_key="idem-9")

        assert decode_frame(transport.requests[0].body).header["idempotency_key"] == "idem-9"

    async def test_declared_idempotent_skips_key_generation(self) -> None:
        selector = _Selector("http://a")
        transport = _Transport(_ok())

        await _client(selector, transport=transport).call("demo", "echo", b"", idempotent=True)

        assert "idempotency_key" not in decode_frame(transport.requests[0].body).header

    async def test_empty_tenant_omits_header(self) -> None:
        selector = _Selector("http://a")
        transport = _Transport(_ok())

        await _client(selector, transport=transport, tenant="").call("demo", "echo", b"")

        assert RPC_TENANT_HEADER not in [name for name, _ in transport.requests[0].headers]


class TestCallGuards(UnitCase):
    """本地先拦：名称非法、熔断打开、无可用实例。"""

    async def test_invalid_name_is_rejected_locally(self) -> None:
        transport = _Transport()
        client = _client(_Selector("http://a"), transport=transport)

        with pytest.raises(ParamError):
            await client.call("", "echo")

        assert transport.requests == []

    async def test_invalid_deadline_is_rejected_at_construction(self) -> None:
        with pytest.raises(ParamError):
            _client(_Selector("http://a"), deadline_ms=-1)

    async def test_open_circuit_fails_fast(self) -> None:
        transport = _Transport()
        circuit = _Circuit(allow=False)
        client = _client(_Selector("http://a"), transport=transport, circuit=circuit)

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.layer == "system"
        assert caught.value.category is ErrorCategory.TRANSIENT
        assert transport.requests == []

    async def test_instance_unavailable_maps_to_public_error(self) -> None:
        selector = _Selector("http://a")
        selector.unavailable = InstanceUnavailable("空了", pool_key="msg", reason="empty_snapshot")

        with pytest.raises(InstanceUnavailableError) as caught:
            await _client(selector).call("demo", "echo", b"")

        assert caught.value.pool_key == "msg"
        assert caught.value.reason == "empty_snapshot"
        assert "empty_snapshot" in str(caught.value.message)


class TestRetry(UnitCase):
    """重试中间层：分类、退避、幂等键、调用链预算、实例切换。"""

    async def test_transient_error_retries_then_succeeds(self) -> None:
        selector = _Selector("http://a", "http://b")
        clock = _Clock()
        transport = _Transport(_status(429), _ok(b"late"))
        client = _client(selector, transport=transport, clock=clock, policy=_single_retry())

        reply = await client.call("demo", "echo", b"")

        assert reply.payload == b"late"
        assert clock.sleeps == [100]
        # 429 说明实例可达：健康反馈是成功，不是失败。
        assert selector.releases[0] == ("http://a", InstanceOutcome.SUCCESS)
        # 确定未执行（有限流的 429）→ 下一跳排除原实例。
        assert list(selector.acquires[1].excluded) == ["http://a"]
        assert selector.acquires[1].preferred is None
        assert transport.requests[0].target == transport.requests[1].target

    async def test_unknown_outcome_retries_on_same_instance(self) -> None:
        selector = _Selector("http://a", "http://b")
        transport = _Transport(RpcTransportTimeoutError("超了"), _ok(b"late"))
        client = _client(selector, transport=transport, policy=_single_retry())

        reply = await client.call("demo", "echo", b"")

        assert reply.payload == b"late"
        # 结果未知：只允许回原实例，不能换实例重放一个可能已执行的调用。
        assert list(selector.acquires[1].excluded) == []
        assert selector.acquires[1].preferred == "http://a"

    async def test_exhausted_retries_report_attempts_and_backoff(self) -> None:
        selector = _Selector("http://a", "http://b")
        transport = _Transport(_status(429), _status(429))
        client = _client(selector, transport=transport, policy=_single_retry())

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.attempts == 2
        assert caught.value.backoff_ms == (100,)
        assert len(transport.requests) == 2

    async def test_non_retryable_error_is_raised_once(self) -> None:
        transport = _Transport(_status(413))
        client = _client(_Selector("http://a"), transport=transport, policy=_single_retry())

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.code == 350006
        assert len(transport.requests) == 1

    async def test_probe_failure_is_not_retried(self) -> None:
        selector = _Selector("http://a")
        selector.probe = True
        transport = _Transport(_status(429))
        client = _client(selector, transport=transport, policy=_single_retry())

        with pytest.raises(RpcCallError):
            await client.call("demo", "echo", b"")

        # 半开探测失败：续摘已由 release 完成，继续重试等于绕过「半开只放一个」。
        assert len(transport.requests) == 1

    async def test_upstream_smaller_retry_budget_blocks_retry(self) -> None:
        transport = _Transport(_status(429))
        client = _client(_Selector("http://a"), transport=transport, policy=_single_retry())

        with pytest.raises(RpcCallError):
            await client.call("demo", "echo", b"", retry_budget=0)

        assert len(transport.requests) == 1

    async def test_retry_budget_is_propagated_to_frame(self) -> None:
        transport = _Transport(_ok())
        client = _client(_Selector("http://a"), transport=transport)

        await client.call("demo", "echo", b"", retry_budget=1)

        assert decode_frame(transport.requests[0].body).header["retry_budget"] == 1


class TestTransportGradients(UnitCase):
    """四条异常梯度与非 200 的映射。"""

    async def test_timeout_maps_to_call_timeout(self) -> None:
        transport = _Transport(RpcTransportTimeoutError("超了"))
        client = _client(_Selector("http://a"), transport=transport, policy=RetryPolicy(max_retries=0))

        with pytest.raises(RpcCallTimeoutError) as caught:
            await client.call("demo", "echo", b"", deadline_ms=800)

        assert caught.value.budget_ms == 800
        assert "demo.echo" in str(caught.value.message)

    async def test_protocol_error_maps_to_protocol_layer(self) -> None:
        transport = _Transport(RpcTransportProtocolError("帧坏了"))
        client = _client(_Selector("http://a"), transport=transport, policy=RetryPolicy(max_retries=0))

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.layer == "protocol"
        assert caught.value.retryable is False

    async def test_closed_error_maps_to_retryable_transport(self) -> None:
        transport = _Transport(RpcTransportClosedError("断了", phase=PHASE_CONNECT))
        client = _client(_Selector("http://a"), transport=transport, policy=RetryPolicy(max_retries=0))

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.layer == "transport"
        assert caught.value.retryable is True
        assert caught.value.category is ErrorCategory.TRANSIENT

    async def test_non_200_maps_to_status_error(self) -> None:
        transport = _Transport(_status(500))
        client = _client(_Selector("http://a"), transport=transport, policy=RetryPolicy(max_retries=0))

        with pytest.raises(RpcCallError) as caught:
            await client.call("demo", "echo", b"")

        assert caught.value.code == 0
        assert "HTTP 500" in str(caught.value.message)

    async def test_cancellation_releases_lease(self) -> None:
        selector = _Selector("http://a")
        client = _client(selector, transport=_Transport(asyncio.CancelledError()))

        with pytest.raises(asyncio.CancelledError):
            await client.call("demo", "echo", b"")

        # 取消不套用失败反馈（无 outcome），但租约必须归还，否则在途计数泄漏。
        assert selector.releases == [("http://a", None)]


class TestOutcomeDerivation(UnitCase):
    """实例健康折算与「可能已执行」判定。"""

    def test_transport_failures_are_failure(self) -> None:
        for cause in (RpcTransportTimeoutError("x"), RpcTransportClosedError("y", phase=PHASE_CONNECT)):
            error = RpcCallError(0, "wrapped", layer="transport")
            error.__cause__ = cause

            assert RpcClient._outcome_of(error) is InstanceOutcome.FAILURE

    def test_protocol_layer_is_neutral(self) -> None:
        error = RpcCallError(0, "坏了", layer="protocol")

        assert RpcClient._outcome_of(error) is InstanceOutcome.NEUTRAL

    def test_business_error_is_success_for_instance(self) -> None:
        error = RpcCallError(350001, "业务拒绝", layer="business")

        assert RpcClient._outcome_of(error) is InstanceOutcome.SUCCESS

    def test_may_have_executed_for_closed_error_depends_on_phase(self) -> None:
        not_sent = RpcCallError(0, "wrapped", layer="transport")
        not_sent.__cause__ = RpcTransportClosedError("连不上", phase=PHASE_CONNECT)
        maybe = RpcCallError(0, "wrapped", layer="transport")
        maybe.__cause__ = RpcTransportClosedError("读到一半", phase=PHASE_READ_BODY)

        assert RpcClient._may_have_executed(not_sent) is False
        assert RpcClient._may_have_executed(maybe) is True

    def test_may_have_executed_for_other_transport_causes(self) -> None:
        for cause in (RpcTransportTimeoutError("x"), RpcTransportProtocolError("y"), RpcTransportError("z")):
            error = RpcCallError(0, "wrapped", layer="transport")
            error.__cause__ = cause

            assert RpcClient._may_have_executed(error) is True

    def test_may_have_executed_for_deadline_code(self) -> None:
        assert RpcClient._may_have_executed(RpcCallTimeoutError()) is True

    def test_may_have_executed_for_unknown_category(self) -> None:
        error = RpcCallError(0, "未知", category=ErrorCategory.UNKNOWN)

        assert RpcClient._may_have_executed(error) is True

    def test_may_have_executed_for_protocol_layer(self) -> None:
        assert RpcClient._may_have_executed(RpcCallError(0, "坏了", layer="protocol")) is True

    def test_business_error_may_not_have_executed(self) -> None:
        assert RpcClient._may_have_executed(RpcCallError(350001, "拒绝", layer="business")) is False


class TestLifecycle(UnitCase):
    """流式入口与客户端生命周期。"""

    def test_stream_returns_lazy_handle(self) -> None:
        transport = _Transport()
        client = _client(_Selector("http://a"), transport=transport, deadline_ms=1500)

        handle = client.stream("demo", "ticker", b"5", headers={"k": "v"}, trace_id="t-1", caller="svc")

        assert isinstance(handle, RpcStream)
        # 构造不发请求：流式入口只组装句柄，进入上下文才发。
        assert transport.requests == []
        assert handle._budget_ms == 1500

    def test_stream_rejects_invalid_name(self) -> None:
        client = _client(_Selector("http://a"))

        with pytest.raises(ParamError):
            client.stream("demo", "bad name")

    def test_stream_request_factory_uses_selected_origin(self) -> None:
        client = _client(_Selector("http://a"), deadline_ms=1500)
        handle = client.stream("demo", "ticker", b"5")

        request = handle._request_factory("http://b")

        assert (request.origin, request.target) == ("http://b", "/rpc/demo/ticker/stream")
        assert request.trace is not None
        assert request.trace.request_id == handle._request_id

    async def test_aclose_closes_transport(self) -> None:
        transport = _Transport()
        client = _client(_Selector("http://a"), transport=transport)

        await client.aclose()

        assert transport.closed is True

    async def test_async_context_closes_transport(self) -> None:
        transport = _Transport()
        client = _client(_Selector("http://a"), transport=transport)

        async with client as entered:
            assert entered is client

        assert transport.closed is True

    def test_default_collaborators_are_constructed(self) -> None:
        client = RpcClient(_Selector("http://a"))  # type: ignore[arg-type]

        # 生产缺省：真 h2 传输 + 缺省策略 + 恒闭合熔断（零回归），预算取缺省值。
        assert isinstance(client._transport, H2Transport)
        assert isinstance(client._retry_policy, RetryPolicy)
        assert isinstance(client._circuit, NullCircuitBreaker)
        assert client._deadline_ms > 0
