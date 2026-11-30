"""链路契约与上下文贯穿（Kiwi 2985）。

为什么钉住：本域是日志 / 审计 / 跨服务链路的唯一取值入口，五处错了会让整条链断在某一跳：
① id 形态（32 位 / 16 位 hex）必须与 OTel 一致，否则 Tempo 关联不上；
② span 上下文进入 / 退出必须成对复位（异常路径也要复位，否则后续请求串到上一条链）；
③ OTel 为事实源：有活动 span 时以它为准，无活动 span 才退回上下文变量；
④ 父 span 只能取自当前上下文（不跨协程泄漏）；
⑤ 提供者按配置解析并传契约版本。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from contextlib import suppress
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, TraceFlags
from opentelemetry.trace import SpanContext as OtelSpanContext

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.context import (
    get_current_span_id,
    reset_current_span_id,
    reset_current_trace_id,
    set_current_span_id,
    set_current_trace_id,
)
from bms_core.testing.case import UnitCase
from bms_core.tracing import base as tracing_base
from bms_core.tracing.base import (
    SPAN_ID_LENGTH,
    TRACE_ID_HEADER,
    TRACE_ID_LENGTH,
    BaseTracer,
    SpanContext,
    current_span,
    current_trace_id,
    get_tracer,
    new_span_id,
    new_trace_id,
    otel_trace_id,
    resolve_span_id,
    resolve_trace_id,
)

pytestmark = pytest.mark.kiwi_id(2985)


class _RecordingTracer(BaseTracer):
    """记录 span 启停的链路实现（只用于验证基座编排）。"""

    def __init__(self) -> None:
        self.started: ConcurrentStableList[SpanContext] = ConcurrentStableList()
        self.ended: ConcurrentStableList[SpanContext] = ConcurrentStableList()

    def describe(self) -> str:
        """元信息描述。"""
        return "记录用链路实现"

    async def start_span(
        self,
        name: str,
        *,
        attributes: ConcurrentStableDict[str, object] | None = None,
        parent: SpanContext | None = None,
    ) -> SpanContext:
        """开启 span（父 span 取当前上下文）。"""
        span = SpanContext(
            trace_id=parent.trace_id if parent is not None else new_trace_id(),
            span_id=new_span_id(),
            name=name,
            parent_span_id=parent.span_id if parent is not None else None,
            attributes=None if attributes is None else ConcurrentStableFrozenDict(attributes),
        )
        self.started.add(span)
        return span

    async def end_span(self, span: SpanContext) -> None:
        """结束 span。"""
        self.ended.add(span)


class TestConstants(UnitCase):
    """常量与 id 形态。"""

    def test_constants(self) -> None:
        """链路头名与 id 长度（与 OTel 同形态）。"""
        assert TRACE_ID_HEADER == "X-Trace-Id"
        assert TRACE_ID_LENGTH == 32
        assert SPAN_ID_LENGTH == 16

    def test_new_ids(self) -> None:
        """新生成链路 id 为 32 位 hex、span id 为 16 位 hex，且互不相同。"""
        first = new_trace_id()
        second = new_trace_id()

        assert len(first) == TRACE_ID_LENGTH
        assert len(new_span_id()) == SPAN_ID_LENGTH
        assert first != second

    def test_span_context_is_frozen(self) -> None:
        """span 上下文不可变（跨协程传递时不被就地改写）。"""
        span = SpanContext(trace_id="t" * 32, span_id="s" * 16, name="http.request")

        with pytest.raises(FrozenInstanceError):
            cast("Any", span).name = "changed"

    def test_contract_is_abstract(self) -> None:
        """抽象启停未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseTracer)()


class TestSpanContextManager(UnitCase):
    """span 异步上下文：进入开启、退出结束、异常亦复位。"""

    async def test_span_sets_and_resets_context(self) -> None:
        """进入时写当前 span / 链路 id，退出后全部复位。"""
        tracer = _RecordingTracer()

        async with tracer.span("http.request", attributes=ConcurrentStableDict({"route": "/x"})) as span:
            assert current_span() is span
            assert current_trace_id() == span.trace_id
            assert get_current_span_id() == span.span_id

        assert current_span() is None
        assert current_trace_id() is None
        assert get_current_span_id() is None
        assert list(tracer.ended) == [span]
        assert list(tracer.started) == [span]

    async def test_nested_span_takes_parent_from_context(self) -> None:
        """嵌套 span 的父取自当前上下文（不跨协程泄漏）。"""
        tracer = _RecordingTracer()

        async with tracer.span("outer") as outer, tracer.span("inner") as inner:
            assert inner.parent_span_id == outer.span_id
            assert inner.trace_id == outer.trace_id

        assert len(tracer.started) == 2

    async def test_exception_path_still_ends_span(self) -> None:
        """上下文体抛错也要结束 span 并复位上下文。"""
        tracer = _RecordingTracer()

        with pytest.raises(RuntimeError):
            async with tracer.span("boom"):
                raise RuntimeError("business failed")

        assert len(tracer.ended) == 1
        assert current_span() is None
        assert current_trace_id() is None


class TestResolve(UnitCase):
    """取值口径：OTel 优先、上下文变量回退。"""

    def test_no_active_span_returns_none(self) -> None:
        """无 OTel 活动 span 且无上下文变量时全为 None。"""
        assert otel_trace_id() is None
        assert resolve_trace_id() is None
        assert resolve_span_id() is None
        assert current_span() is None

    def test_context_variable_is_fallback(self) -> None:
        """无 OTel 活动 span 时回退上下文变量（占位链路 / 中间件写入）。"""
        trace_token = set_current_trace_id("a" * 32)
        span_token = set_current_span_id("b" * 16)
        try:
            assert resolve_trace_id() == "a" * 32
            assert resolve_span_id() == "b" * 16
        finally:
            reset_current_span_id(span_token)
            reset_current_trace_id(trace_token)

    def test_otel_span_wins(self) -> None:
        """有 OTel 活动 span 时以它为准（与 Tempo 对齐）。"""
        span_context = OtelSpanContext(
            trace_id=0x0123456789ABCDEF0123456789ABCDEF,
            span_id=0x0123456789ABCDEF,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        token = otel_context.attach(trace.set_span_in_context(NonRecordingSpan(span_context)))
        try:
            assert otel_trace_id() == "0123456789abcdef0123456789abcdef"
            assert resolve_span_id() == "0123456789abcdef"
            assert resolve_trace_id() == "0123456789abcdef0123456789abcdef"
        finally:
            with suppress(Exception):
                otel_context.detach(token)


class TestProvider(UnitCase):
    """依赖注入提供者：按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        """取应用装配的链路器，并按契约版本校验。"""
        sentinel = SimpleNamespace(name="tracer")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(tracing_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_tracer(cast("Any", request)) is sentinel
        assert list(calls) == [("tracer", settings.tracer.provider, BaseTracer.contract_version)]
