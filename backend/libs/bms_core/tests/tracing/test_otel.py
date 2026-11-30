"""OpenTelemetry 链路真实实现（Kiwi 2987）。

为什么钉住：`OtelTracer` 决定日志里的 trace_id 能否与 Tempo 对上，四条分支错了会「看似有链路、
实际对不上」：
① 有效 provider：span 必须走 SDK，并 attach 上下文让自动埋点挂对父链；
② 结束 span 必须 end + detach（否则上下文泄漏到后续请求）；
③ 未知 span 结束要忽略（重复结束不抛错）；
④ 无有效 provider：退回本地占位 id 并维持父子链（未开 OTel 也不丢链路）。

SDK 侧一律用官方 `TracerProvider` / `NoOpTracer`（不自定义 trace 替身）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NoOpTracer

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.testing.case import UnitCase
from bms_core.tracing.base import SPAN_ID_LENGTH, TRACE_ID_LENGTH, SpanContext, new_span_id, new_trace_id
from bms_core.tracing.otel import OtelTracer

pytestmark = pytest.mark.kiwi_id(2987)


class _ProviderCase(UnitCase):
    """公共前置：独立 SDK provider（不进全局，测完关闭）。"""

    provider: TracerProvider

    async def setup_layer(self) -> None:
        """建独立 provider 与链路实现。"""
        await super().setup_layer()
        self.provider = TracerProvider(sampler=ALWAYS_ON)
        self.tracer = OtelTracer(tracer=self.provider.get_tracer("bms-test"))

    async def cleanup_layer(self) -> None:
        """关闭 provider（flush 后台导出）。"""
        self.provider.shutdown()
        await super().cleanup_layer()


class TestWithProvider(_ProviderCase):
    """有效 provider：真实 SDK span。"""

    async def test_start_span_returns_sdk_ids(self) -> None:
        """span 的链路 id / span id 取 SDK 真实值（32 / 16 位 hex）。"""
        span = await self.tracer.start_span("http.request", attributes=ConcurrentStableDict({"route": "/x"}))

        assert len(span.trace_id) == TRACE_ID_LENGTH
        assert len(span.span_id) == SPAN_ID_LENGTH
        assert span.parent_span_id is None
        assert span.attributes is not None
        assert dict(span.attributes) == {"route": "/x"}

        await self.tracer.end_span(span)

    async def test_child_span_takes_sdk_parent(self) -> None:
        """嵌套 span 的父 id 取 SDK 父 span（自动埋点同链）。"""
        outer = await self.tracer.start_span("outer")
        inner = await self.tracer.start_span("inner")

        try:
            assert inner.trace_id == outer.trace_id
            assert inner.parent_span_id == outer.span_id
        finally:
            await self.tracer.end_span(inner)
            await self.tracer.end_span(outer)

    async def test_end_unknown_span_is_ignored(self) -> None:
        """未知 span 结束直接忽略（重复结束不抛错）。"""
        await self.tracer.end_span(SpanContext(trace_id="a" * 32, span_id="b" * 16, name="unknown"))

    async def test_attributes_none_is_preserved(self) -> None:
        """无属性时 span 上下文的属性为空。"""
        span = await self.tracer.start_span("http.request")
        try:
            assert span.attributes is None
        finally:
            await self.tracer.end_span(span)


class TestWithoutProvider(UnitCase):
    """无有效 provider：退回本地占位 id 并维持父子链。"""

    async def test_root_span_falls_back_to_local_ids(self) -> None:
        """无父、无当前上下文：本地生成链路 id。"""
        tracer = OtelTracer(tracer=NoOpTracer())

        span = await tracer.start_span("http.request")

        assert len(span.trace_id) == TRACE_ID_LENGTH
        assert len(span.span_id) == SPAN_ID_LENGTH
        assert span.parent_span_id is None
        assert span.attributes is None

    async def test_parent_span_is_preserved(self) -> None:
        """给定父 span 时继承链路 id 并记父 span id（远端父口径）。"""
        tracer = OtelTracer(tracer=NoOpTracer())
        parent = SpanContext(
            trace_id=new_trace_id(),
            span_id=new_span_id(),
            name="upstream",
            attributes=ConcurrentStableFrozenDict({"from": "remote"}),
        )

        span = await tracer.start_span("http.request", attributes=ConcurrentStableDict({"a": 1}), parent=parent)

        assert span.trace_id == parent.trace_id
        assert span.parent_span_id == parent.span_id
        assert span.attributes is not None

    async def test_incomplete_parent_is_not_used_as_remote_context(self) -> None:
        """父 span 缺 id 时不构造远端上下文；本地占位 span 沿用父的空键（不臆造 id）。"""
        tracer = OtelTracer(tracer=NoOpTracer())
        parent = SpanContext(trace_id="", span_id="", name="broken")

        span = await tracer.start_span("http.request", parent=parent)

        assert span.trace_id == ""
        assert span.parent_span_id == ""

    async def test_end_span_is_noop_without_provider(self) -> None:
        """无 provider 时结束 span 无副作用（未登记即忽略）。"""
        tracer = OtelTracer(tracer=NoOpTracer())
        span = await tracer.start_span("http.request")

        await tracer.end_span(span)
