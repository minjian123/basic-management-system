"""链路占位实现（Kiwi 2986）。

为什么钉住：未开启 OTel 时占位链路仍要维持「链路贯穿」——任一处返回值缺 id 或父子链断掉，
日志里就会丢 trace_id，排查时无法把一次请求的日志串起来。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.context import reset_current_trace_id, set_current_trace_id
from bms_core.testing.case import UnitCase
from bms_core.tracing.base import SPAN_ID_LENGTH, TRACE_ID_LENGTH, SpanContext
from bms_core.tracing.null import NullTracer

pytestmark = pytest.mark.kiwi_id(2986)


class TestNullTracer(UnitCase):
    """占位链路：id 形态、父子链与上下文继承。"""

    async def test_root_span_generates_new_trace_id(self) -> None:
        """链路起点：新生成 32 位链路 id 与 16 位 span id，无父。"""
        span = await NullTracer().start_span("http.request")

        assert len(span.trace_id) == TRACE_ID_LENGTH
        assert len(span.span_id) == SPAN_ID_LENGTH
        assert span.parent_span_id is None
        assert span.attributes is None

    async def test_child_inherits_parent_trace(self) -> None:
        """有父 span 时继承链路 id，并把父 span id 记进上下文。"""
        tracer = NullTracer()
        parent = await tracer.start_span("outer")

        child = await tracer.start_span("inner", parent=parent)

        assert child.trace_id == parent.trace_id
        assert child.parent_span_id == parent.span_id
        assert child.span_id != parent.span_id

    async def test_current_trace_id_is_reused(self) -> None:
        """无父但有当前上下文链路 id（入站中间件写入）时复用该 id。"""
        token = set_current_trace_id("c" * TRACE_ID_LENGTH)
        try:
            span = await NullTracer().start_span("http.request")
        finally:
            reset_current_trace_id(token)

        assert span.trace_id == "c" * TRACE_ID_LENGTH

    async def test_attributes_become_frozen_snapshot(self) -> None:
        """属性转只读快照（调用方后续改动不影响已开启的 span）。"""
        attributes: ConcurrentStableDict[str, object] = ConcurrentStableDict({"route": "/x"})
        span: SpanContext = await NullTracer().start_span("http.request", attributes=attributes)

        attributes.set("route", "/y")

        assert span.attributes is not None
        assert dict(span.attributes) == {"route": "/x"}

    async def test_end_span_is_noop(self) -> None:
        """结束 span 不上报、不改上下文。"""
        tracer = NullTracer()
        span = await tracer.start_span("http.request")

        await tracer.end_span(span)

        assert span.trace_id
