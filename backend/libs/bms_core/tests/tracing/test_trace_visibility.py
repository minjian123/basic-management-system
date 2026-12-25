"""链路追踪可见性（Kiwi 3652）：W3C traceparent 传播、同链路 trace_id、日志字段与 OTel 事实源。

进程内验证（不监听端口、不起容器）：httpx 自动埋点经假连接池捕获出站 traceparent，FastAPI 入站自动提取为
同一 trace 的父链；OTel 活动 span 经 TraceIdMiddleware 优先成为请求 trace_id，日志上下文同时携带
trace_id / request_id。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportMissingTypeStubs=false

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from bms_core.api.middleware import TraceIdMiddleware
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import (
    reset_current_request_id,
    set_current_request_id,
)
from bms_core.core.logging import _add_context_fields
from bms_core.testing.case import UnitCase
from bms_core.tracing.base import TRACE_ID_HEADER, resolve_trace_id

pytestmark = pytest.mark.kiwi_id(3652)

_INBOUND_TRACE_ID = "0123456789abcdef0123456789abcdef"


class _FakeHttpcoreResponse:
    """假 httpcore 响应（仅返回成功状态与固定流）。"""

    def __init__(self) -> None:
        self.status: Any = 200
        self.headers: Any = []
        self.stream: Any = iter((b"ok",))
        self.extensions: Any = {}


class _CapturePool:
    """假 httpcore 连接池：捕获 httpx 自动埋点注入后的出站请求头。"""

    def __init__(self) -> None:
        self.requests: ConcurrentStableList[Any] = ConcurrentStableList()

    def __enter__(self) -> _CapturePool:
        """进入连接池（无资源）。"""
        return self

    def __exit__(self, *args: object) -> None:
        """退出连接池（无资源）。"""
        del args

    def handle_request(self, req: Any) -> _FakeHttpcoreResponse:
        """捕获请求对象（含 traceparent 头）并返回假响应。"""
        self.requests.add(req)
        return _FakeHttpcoreResponse()


class _ProbeDownstream:
    """下游 ASGI 应用：记录日志上下文字段并返回 200。"""

    def __init__(self, events: ConcurrentStableList[Any]) -> None:
        self.events = events

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        del receive
        fields = _add_context_fields(cast("Any", None), "info", cast("Any", ConcurrentStableDict()))
        self.events.add(fields)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def _scope(*, headers: ConcurrentStableFrozenList[Any] | None = None) -> Any:
    """构造最小 HTTP ASGI scope。"""
    return ConcurrentStableDict(
        {
            "type": "http",
            "method": "GET",
            "path": "/probe",
            "headers": headers if headers is not None else ConcurrentStableFrozenList(),
            "state": ConcurrentStableDict(),
        }
    )


class TestCrossServiceTrace(UnitCase):
    """httpx → FastAPI 跨服务同链路与 W3C traceparent 父子 span。"""

    async def test_httpx_injects_and_fastapi_extracts_same_trace(self) -> None:
        """客户端 span 自动注入 traceparent；FastAPI 入站提取为同 trace 子 span。"""
        provider = TracerProvider(sampler=ALWAYS_ON)
        exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        previous_textmap = propagate.get_global_textmap()
        propagate.set_global_textmap(TraceContextTextMapPropagator())

        app = FastAPI()

        @app.get("/echo")
        async def echo(request: Request) -> Any:  # pyright: ignore[reportUnusedFunction]
            span = trace.get_current_span()
            span_context = span.get_span_context()
            return {
                "trace_id": format(span_context.trace_id, "032x"),
                "span_id": format(span_context.span_id, "016x"),
                "valid": span_context.is_valid,
            }

        pool = _CapturePool()
        transport = httpx.HTTPTransport()
        cast("Any", transport)._pool = pool
        httpx_instrumentor = HTTPXClientInstrumentor()
        try:
            httpx_instrumentor.instrument(tracer_provider=provider)
            FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
            tracer = provider.get_tracer("bms_core.test.visibility")
            with (
                httpx.Client(transport=transport) as client,
                tracer.start_as_current_span("client-call") as client_span,
            ):
                client_response = client.get("http://downstream.example/api/v1/echo")
            assert client_response.status_code == 200
            captured = pool.requests
            assert len(captured) == 1
            raw_headers = {key.decode("ascii").lower(): value.decode("ascii") for key, value in captured[0].headers}
            traceparent = raw_headers.get("traceparent")
            assert traceparent is not None
            parts = traceparent.split("-")
            assert len(parts) == 4
            assert parts[0] == "00"
            assert parts[1] == format(client_span.get_span_context().trace_id, "032x")
            assert len(parts[2]) == 16
            assert all(char in "0123456789abcdef" for char in parts[2])
            assert (int(parts[3], 16) & 0x01) == 0x01

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://downstream"
            ) as async_client:
                server_response = await async_client.get("/echo", headers={"traceparent": traceparent})
            assert server_response.status_code == 200
            payload = server_response.json()
            assert payload["valid"] is True
            assert payload["trace_id"] == parts[1]
            assert payload["span_id"] != parts[2]
            server_spans = [
                span for span in exporter.get_finished_spans() if span.name == "GET /echo" and span.parent is not None
            ]
            assert server_spans, "FastAPI 入站应生成父链挂接的服务端 span"
            server_parent = server_spans[0].parent
            assert server_parent is not None
            assert format(server_parent.span_id, "016x") == parts[2]
        finally:
            httpx_instrumentor.uninstrument()
            FastAPIInstrumentor.uninstrument_app(app)
            propagate.set_global_textmap(previous_textmap)
            provider.shutdown()


class TestTraceContextAndLogs(UnitCase):
    """OTel 为 trace id 事实源；TraceIdMiddleware 与日志上下文字段一致。"""

    async def test_otel_trace_id_wins_and_logs_carry_trace_and_request(self) -> None:
        """活动 OTel span 覆盖入站 X-Trace-Id；日志字段携带同一 trace_id 与 request_id。"""
        provider = TracerProvider(sampler=ALWAYS_ON)
        tracer = provider.get_tracer("bms_core.test.visibility")
        events: ConcurrentStableList[Any] = ConcurrentStableList()
        middleware = TraceIdMiddleware(cast("Any", _ProbeDownstream(events)))
        span = tracer.start_span("server-request")
        expected_trace_id = format(span.get_span_context().trace_id, "032x")
        context_token = otel_context.attach(trace.set_span_in_context(span))
        request_token = set_current_request_id("req-3652")
        raw_headers = ConcurrentStableFrozenList(
            (
                (TRACE_ID_HEADER.lower().encode("ascii"), b"inbound-should-lose"),
                (b"x-request-id", b"req-header"),
            )
        )
        sent: ConcurrentStableList[Any] = ConcurrentStableList()

        async def send(message: Any) -> None:
            sent.add(message)

        async def receive() -> Any:
            return {"type": "http.request", "body": b"", "more_body": False}

        try:
            scope = _scope(headers=raw_headers)
            await middleware(scope, receive, send)

            assert scope["state"]["trace_id"] == expected_trace_id
            response_start = sent[0]
            response_headers = {
                key.decode("ascii").lower(): value.decode("ascii") for key, value in response_start["headers"]
            }
            assert response_headers[TRACE_ID_HEADER.lower()] == expected_trace_id
            fields = events[0]
            assert fields.get("trace_id") == expected_trace_id
            assert fields.get("request_id") == "req-3652"
            assert resolve_trace_id() == expected_trace_id
        finally:
            reset_current_request_id(request_token)
            otel_context.detach(context_token)
            span.end()
            provider.shutdown()

    async def test_inbound_trace_header_used_when_no_otel_span(self) -> None:
        """无活动 OTel span 时沿用入站 X-Trace-Id（兼容既有透传口径）。"""
        events: ConcurrentStableList[Any] = ConcurrentStableList()
        middleware = TraceIdMiddleware(cast("Any", _ProbeDownstream(events)))
        sent: ConcurrentStableList[Any] = ConcurrentStableList()

        async def send(message: Any) -> None:
            sent.add(message)

        async def receive() -> Any:
            return {"type": "http.request", "body": b"", "more_body": False}

        scope = _scope(
            headers=ConcurrentStableFrozenList(
                ((TRACE_ID_HEADER.lower().encode("ascii"), _INBOUND_TRACE_ID.encode("ascii")),)
            )
        )
        await middleware(scope, receive, send)

        assert scope["state"]["trace_id"] == _INBOUND_TRACE_ID
        assert events[0].get("trace_id") == _INBOUND_TRACE_ID
        headers = {key.decode("ascii").lower(): value.decode("ascii") for key, value in sent[0]["headers"]}
        assert headers[TRACE_ID_HEADER.lower()] == _INBOUND_TRACE_ID
