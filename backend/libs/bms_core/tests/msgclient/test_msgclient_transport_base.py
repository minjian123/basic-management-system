"""传输层契约（Kiwi 2666）：阶段语义、异常梯度、请求 / 响应值对象。

为什么这层要测：`phase` 是「能不能换实例重发」的唯一判据，判错就是重放一次已提交的调用：
① 建连失败被标成 `await_headers` → 换实例逻辑以为「可能已执行」而放弃重试（可用性白丢）；
② 读体中断被标成 `send` → 换实例重发一次已经落库的写操作（重复副作用）；
③ 异常梯度不统一 → 调用方按类型捕获时漏掉某一层，取消被包装成业务错。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.msgclient.transport.base import (
    PHASE_AWAIT_HEADERS,
    PHASE_CONNECT,
    PHASE_READ_BODY,
    PHASE_RESET,
    PHASE_SEND,
    PHASE_UNKNOWN,
    RpcHttpRequest,
    RpcHttpResponse,
    RpcRequestTrace,
    RpcTransport,
    RpcTransportClosedError,
    RpcTransportError,
    RpcTransportProtocolError,
    RpcTransportTimeoutError,
    RpcTransportUnsupportedError,
    TransportStats,
    TransportStream,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2666)


class TestPhases(UnitCase):
    """阶段常量（判定换实例的唯一依据）。"""

    def test_phase_values(self) -> None:
        assert PHASE_CONNECT == "connect"
        assert PHASE_SEND == "send"
        assert PHASE_AWAIT_HEADERS == "await_headers"
        assert PHASE_READ_BODY == "read_body"
        assert PHASE_RESET == "reset"
        assert PHASE_UNKNOWN == "unknown"

    def test_protocols_exist(self) -> None:
        assert RpcTransport is not None
        assert TransportStream is not None


class TestErrorGradient(UnitCase):
    """异常梯度：同一基类、码为 0、按层可捕获。"""

    def test_base_error_code_is_zero(self) -> None:
        error = RpcTransportError("底层失败")

        assert error.code == 0
        assert str(error) == "底层失败"

    @pytest.mark.parametrize(
        "error_type",
        [RpcTransportTimeoutError, RpcTransportProtocolError, RpcTransportUnsupportedError],
    )
    def test_subclasses_share_base(self, error_type: type[RpcTransportError]) -> None:
        error = error_type("x")

        assert isinstance(error, RpcTransportError)
        assert error.code == 0

    def test_closed_error_is_base_too(self) -> None:
        assert isinstance(RpcTransportClosedError("x"), RpcTransportError)


class TestClosedPhase(UnitCase):
    """关闭异常的阶段与「可能已执行」判定。"""

    def test_default_phase_is_unknown(self) -> None:
        error = RpcTransportClosedError("x")

        assert error.phase == PHASE_UNKNOWN
        assert error.may_have_been_sent is True

    @pytest.mark.parametrize("phase", [PHASE_CONNECT, PHASE_SEND])
    def test_not_sent_phases(self, phase: str) -> None:
        assert RpcTransportClosedError("x", phase=phase).may_have_been_sent is False

    @pytest.mark.parametrize("phase", [PHASE_AWAIT_HEADERS, PHASE_READ_BODY, PHASE_RESET, PHASE_UNKNOWN])
    def test_may_have_been_sent_phases(self, phase: str) -> None:
        assert RpcTransportClosedError("x", phase=phase).may_have_been_sent is True


class TestValueObjects(UnitCase):
    """请求 / 响应 / 快照值对象。"""

    def test_request_trace(self) -> None:
        trace = RpcRequestTrace(request_id="r-1", service="demo", method="get")

        assert (trace.request_id, trace.service, trace.method) == ("r-1", "demo", "get")

    def test_request_defaults_trace_to_none(self) -> None:
        request = RpcHttpRequest(
            origin="http://127.0.0.1:8000",
            target="/rpc/demo/echo",
            headers=(("content-type", "application/x-msg-frame"),),
            body=b"frame",
            timeout_ms=1000,
        )

        assert request.trace is None
        assert request.headers[0][0] == "content-type"

    def test_request_with_trace(self) -> None:
        trace = RpcRequestTrace(request_id="r-1", service="demo", method="get")
        request = RpcHttpRequest(
            origin="http://127.0.0.1:8000",
            target="/rpc/demo/echo",
            headers=(),
            body=b"",
            timeout_ms=1,
            trace=trace,
        )

        assert request.trace is trace

    def test_response_fields(self) -> None:
        response = RpcHttpResponse(status=200, headers=(("a", "b"),), body=b"ok", stream_id=7)

        assert (response.status, response.body, response.stream_id) == (200, b"ok", 7)

    def test_transport_stats(self) -> None:
        stats = TransportStats(connections=2, open_streams=3)

        assert (stats.connections, stats.open_streams) == (2, 3)
