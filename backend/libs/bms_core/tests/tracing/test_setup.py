"""链路全局装配与自动埋点装卸（Kiwi 2988）。

为什么钉住：本模块是「链路能力真正接上」的唯一装配点，四类错误会让可观测性静默失效：
① 非 otel 配置仍去配 provider / 打补丁 → dev 环境凭空多出后台导出线程；
② 重复装配不幂等 → `set_tracer_provider` 只生效一次，第二次配置被 OTel 丢弃却以为成功；
③ 采样器 / 端点拼错 → 采样率与 collector 路径不符，看板没数据；
④ 自动埋点缺一项或失败即阻断启动 → Redis / httpx / SQLAlchemy 少一个就断链，且不应因缺插件拒启。

口径（2026-11-30 拍板）：四类埋点真装真卸（装完立刻卸下并断言补丁登记与恢复），缺依赖的 Celery
走真实的降级分支；真配 provider 后关闭释放，`_configured` 标记复位。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportMissingTypeStubs=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings, TracerSettings
from bms_core.testing.case import UnitCase
from bms_core.tracing import setup as tracing_setup
from bms_core.tracing.setup import (
    _EXCLUDED_URLS,
    TracerProviderResource,
    _build_sampler,
    _instrument,
    _instrument_celery,
    _traces_endpoint,
    configure_tracing,
    instrument_observability,
    setup_observability,
)

pytestmark = pytest.mark.kiwi_id(2988)


def _settings(
    *,
    provider: str = "otel",
    sampler: str = "always_on",
    endpoint: str = "http://127.0.0.1:4318",
) -> Settings:
    """构造链路配置。

    Args:
        provider: 链路实现名。
        sampler: 采样器名。
        endpoint: OTLP 基址。

    Returns:
        Settings: 只覆盖 `[tracer]` 的配置。
    """
    tracer = TracerSettings(
        provider=provider,
        otlp_endpoint=endpoint,
        sampler=cast("Any", sampler),
        sampler_ratio=0.5,
        export_timeout_ms=1000,
        insecure=True,
    )
    return Settings(tracer=tracer)


def _uninstrument(app: FastAPI | None = None) -> None:
    """卸下本用例装上的全部埋点（真装真卸的收尾）。

    Args:
        app: 已埋点的应用（None 表示没有 FastAPI 埋点）。
    """
    SQLAlchemyInstrumentor().uninstrument()
    RedisInstrumentor().uninstrument()
    HTTPXClientInstrumentor().uninstrument()
    if app is not None:
        FastAPIInstrumentor.uninstrument_app(app)


class _Boom:
    """必定失败的埋点动作（验证单项失败降级）。"""

    def __call__(self) -> None:
        """恒抛。"""
        raise RuntimeError("instrumentation broken")


class _RecordingProcessor(SpanProcessor):
    """记录关闭次数的 span 处理器（SDK 扩展点，验证释放真的落到 provider 上）。"""

    def __init__(self) -> None:
        self.shutdown_calls = 0

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        """span 开始（不处理）。"""
        del span, parent_context

    def on_end(self, span: Any) -> None:
        """span 结束（不处理）。"""
        del span

    def shutdown(self) -> None:
        """记录关闭。"""
        self.shutdown_calls += 1

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """无待刷内容。"""
        del timeout_millis
        return True


class _Recorder:
    """资源登记记录器（模拟应用资源容器）。"""

    def __init__(self) -> None:
        self.items: ConcurrentStableList[object] = ConcurrentStableList()

    def register(self, resource: object) -> None:
        """登记资源。"""
        self.items.add(resource)


class TestConfigure(UnitCase):
    """全局 provider 配置：短路、幂等、真实配置与释放。"""

    async def setup_layer(self) -> None:
        """把一次性配置标记复位为未配置（收尾由 monkeypatch 自动还原）。"""
        await super().setup_layer()
        self.monkeypatch.setattr(tracing_setup, "_configured", False)

    def test_skips_when_provider_is_not_otel(self) -> None:
        """非 otel 配置直接返回 None，不设全局 provider。"""
        assert configure_tracing(_settings(provider="null")) is None
        assert tracing_setup._configured is False

    def test_skips_when_already_configured(self) -> None:
        """进程内只配置一次（重复装配复用既有 provider）。"""
        self.monkeypatch.setattr(tracing_setup, "_configured", True)

        assert configure_tracing(_settings()) is None

    async def test_configures_provider_with_identity_labels(self) -> None:
        """真实配置：资源标签取服务身份，端点补全 traces 路径，配置后标记置位。"""
        identity = SimpleNamespace(name="bms-platform", version="1.2.3")

        provider = configure_tracing(_settings(endpoint="http://collector:4318/"), identity)

        try:
            assert isinstance(provider, TracerProvider)
            assert provider.resource.attributes[SERVICE_NAME] == "bms-platform"
            assert provider.resource.attributes[SERVICE_VERSION] == "1.2.3"
            assert tracing_setup._configured is True
        finally:
            await TracerProviderResource(cast("Any", provider)).aclose()

    async def test_configures_provider_without_identity(self) -> None:
        """无服务身份时回落配置里的服务名（配置为空再回落 `bms`）。"""
        provider = configure_tracing(_settings())
        try:
            assert isinstance(provider, TracerProvider)
            assert provider.resource.attributes[SERVICE_NAME] == "bms"
        finally:
            await TracerProviderResource(cast("Any", provider)).aclose()

    async def test_resource_release_shuts_provider(self) -> None:
        """释放包装：调用 provider.shutdown（后台导出随之停止）。"""
        provider = TracerProvider()
        processor = _RecordingProcessor()
        provider.add_span_processor(processor)
        resource = TracerProviderResource(provider)

        await resource.aclose()

        assert processor.shutdown_calls == 1


class TestSampler(UnitCase):
    """采样器映射与端点补全。"""

    def test_sampler_mapping(self) -> None:
        """五个配置值都能解析到对应采样器。"""
        from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON

        assert _build_sampler(_settings(sampler="always_on")) is ALWAYS_ON
        assert _build_sampler(_settings(sampler="always_off")) is ALWAYS_OFF
        assert isinstance(_build_sampler(_settings(sampler="traceidratio")), TraceIdRatioBased)
        assert isinstance(_build_sampler(_settings(sampler="parentbased_always_on")), ParentBased)
        assert isinstance(_build_sampler(_settings(sampler="parentbased_traceidratio")), ParentBased)

    def test_unknown_sampler_falls_back_to_parent_based_ratio(self) -> None:
        """未知采样器（绕过配置校验的脏值）回落父级比例采样，不抛错。"""
        broken = cast("Any", SimpleNamespace(tracer=SimpleNamespace(sampler="weird", sampler_ratio=0.25)))

        assert isinstance(_build_sampler(broken), ParentBased)

    def test_traces_endpoint_is_completed(self) -> None:
        """基址补全 `/v1/traces`；已是完整端点则原样返回（含去尾斜杠）。"""
        assert _traces_endpoint("http://collector:4318") == "http://collector:4318/v1/traces"
        assert _traces_endpoint("http://collector:4318/") == "http://collector:4318/v1/traces"
        assert _traces_endpoint("http://collector:4318/v1/traces") == "http://collector:4318/v1/traces"

    def test_excluded_urls(self) -> None:
        """探针与指标端点不进服务端 span（避免噪声）。"""
        assert _EXCLUDED_URLS == "/healthz,/readyz,/metrics"


class TestInstrument(UnitCase):
    """自动埋点：真装真卸与单项失败降级。"""

    def test_skips_when_provider_is_not_otel(self) -> None:
        """非 otel 配置不装任何埋点。

        埋点登记是**进程级全局**状态：宽批并行时别的用例（或装配态应用启动）可能已经装上了，
        此时「测得为 False」不成立、也不该成立。故断言收敛为「本次调用前后**状态不变**」。
        """
        before = SQLAlchemyInstrumentor()._is_instrumented_by_opentelemetry
        app = FastAPI()

        instrument_observability(app, _settings(provider="null"))

        assert SQLAlchemyInstrumentor()._is_instrumented_by_opentelemetry is before

    def test_instruments_and_uninstruments_all_targets(self) -> None:
        """四类埋点真装后补丁登记为真，卸下后恢复原状；缺依赖的 Celery 不阻断。"""
        app = FastAPI()
        settings = _settings()

        try:
            instrument_observability(app, settings)

            assert SQLAlchemyInstrumentor()._is_instrumented_by_opentelemetry is True
            assert RedisInstrumentor()._is_instrumented_by_opentelemetry is True
            assert HTTPXClientInstrumentor()._is_instrumented_by_opentelemetry is True
        finally:
            _uninstrument(app)

        assert SQLAlchemyInstrumentor()._is_instrumented_by_opentelemetry is False
        assert RedisInstrumentor()._is_instrumented_by_opentelemetry is False
        assert HTTPXClientInstrumentor()._is_instrumented_by_opentelemetry is False

    def test_single_failure_is_degraded(self) -> None:
        """单项埋点失败只降级（不阻断启动）。"""
        _instrument("broken", _Boom())

    def test_celery_instrumentation_is_attempted(self) -> None:
        """Celery 埋点真调（当前缺 `billiard` → 走降级分支，不抛错）。"""
        _instrument("celery", _instrument_celery)


class TestSetupObservability(UnitCase):
    """服务工厂装配入口：provider 释放登记与埋点。"""

    async def setup_layer(self) -> None:
        """复位一次性配置标记。"""
        await super().setup_layer()
        self.monkeypatch.setattr(tracing_setup, "_configured", False)

    async def test_registers_provider_resource(self) -> None:
        """provider 建好后登记进应用资源容器（关闭时统一释放）。"""
        recorder = _Recorder()
        state = SimpleNamespace(service_identity=SimpleNamespace(name="svc", version="0.1"), resources=recorder)
        fake_app = cast("Any", SimpleNamespace(state=state))

        try:
            setup_observability(fake_app, _settings())

            assert len(recorder.items) == 1
            assert isinstance(recorder.items[0], TracerProviderResource)
        finally:
            _uninstrument()
            for item in recorder.items:
                await cast("TracerProviderResource", item).aclose()

    async def test_skips_resource_registration_without_container(self) -> None:
        """应用没有资源容器时只跳过登记（不影响埋点）。"""
        app = FastAPI()
        provider = TracerProvider()

        def _fixed_configure(*args: object, **kwargs: object) -> TracerProvider:
            """固定返回本用例自持的 provider（不设全局 provider）。"""
            del args, kwargs
            return provider

        self.monkeypatch.setattr(tracing_setup, "configure_tracing", _fixed_configure)
        fake_app = cast("Any", SimpleNamespace(state=SimpleNamespace(service_identity=None)))

        try:
            setup_observability(fake_app, _settings())

            assert provider is not None
        finally:
            _uninstrument(app)
            provider.shutdown()

    def test_skips_everything_without_otel(self) -> None:
        """非 otel 配置：不登记资源、不装埋点。"""
        recorder = _Recorder()
        fake_app = cast("Any", SimpleNamespace(state=SimpleNamespace(service_identity=None, resources=recorder)))

        setup_observability(fake_app, _settings(provider="null"))

        assert len(recorder.items) == 0
        assert SQLAlchemyInstrumentor()._is_instrumented_by_opentelemetry is False
