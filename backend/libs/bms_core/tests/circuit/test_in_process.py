"""真实熔断器与降级策略（Kiwi 3661）：熔断三态 / 隔离 / 覆盖 / 租约 / 配置 / 指标日志。

为什么钉住：熔断是故障时的刹车，三态与边界必须可复现——失败窗口、按依赖隔离、半开探测名额与
租约超时、配置回退与非法配置拒启，以及指标异常不阻断业务、日志不泄露敏感内容。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import ValidationError

from bms_core.circuit import in_process as circuit_module
from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.circuit.in_process import (
    CircuitBreakerOptions,
    CircuitBreakerPolicy,
    InProcessCircuitBreaker,
    InProcessCircuitBreakerFactory,
    SystemCircuitClock,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.config import (
    CircuitBreakerSettings,
    Settings,
)
from bms_core.core.exceptions import PluginError
from bms_core.core.plugin import PluginRegistry
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)


class _FakeClock:
    """可控单调毫秒时钟。"""

    def __init__(self) -> None:
        self.now = 0

    def now_ms(self) -> int:
        """取当前毫秒。"""
        return self.now


class _RecordingLogger:
    """记录型日志门面替身（收集 info / warning 事件与字段）。"""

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


class _RecordingMetrics(BaseMetrics):
    """记录型指标替身（计数 / gauge 均留存标签与值）。"""

    plugin_name = "recording_circuit"
    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()
        self.gauges: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        self.counters.add((name, value, labels))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        self.gauges.add((name, value, labels))

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图（本域未使用）。"""
        del name, value, labels

    def counter_labels(self, name: str) -> ConcurrentStableList[ConcurrentStableDict[str, str]]:
        """取指定计数指标的标签集序列。"""
        rows: ConcurrentStableList[ConcurrentStableDict[str, str]] = ConcurrentStableList()
        for recorded, _value, labels in self.counters:
            if recorded == name and labels is not None:
                rows.add(ConcurrentStableDict(dict(labels)))
        return rows

    def gauge_values(self, name: str, dependency: str) -> ConcurrentStableDict[str, float]:
        """取某依赖的全部状态 gauge 值。"""
        values: ConcurrentStableDict[str, float] = ConcurrentStableDict()
        for recorded, value, labels in self.gauges:
            if recorded == name and labels is not None and labels.get("dependency") == dependency:
                values.set(str(labels.get("state", "")), value)
        return values


class _BoomMetrics(BaseMetrics):
    """计数与 gauge 均抛异常的指标替身。"""

    plugin_name = "boom_circuit"
    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")


def _policy(
    *,
    threshold: int = 2,
    window_ms: int = 1000,
    open_ms: int = 30_000,
    probes: int = 2,
    probe_timeout_ms: int = 30_000,
) -> CircuitBreakerPolicy:
    """造一个参数可控的策略。"""
    return CircuitBreakerPolicy(
        failure_threshold=threshold,
        failure_window_ms=window_ms,
        open_ms=open_ms,
        half_open_max_calls=probes,
        half_open_probe_timeout_ms=probe_timeout_ms,
    )


def _breaker(
    *,
    threshold: int = 2,
    window_ms: int = 1000,
    open_ms: int = 30_000,
    probes: int = 2,
    probe_timeout_ms: int = 30_000,
    metrics: BaseMetrics | None = None,
) -> tuple[InProcessCircuitBreaker, _FakeClock]:
    """造一个熔断器与配套假时钟。"""
    clock = _FakeClock()
    breaker = InProcessCircuitBreaker(
        policy=_policy(
            threshold=threshold,
            window_ms=window_ms,
            open_ms=open_ms,
            probes=probes,
            probe_timeout_ms=probe_timeout_ms,
        ),
        clock=clock,
        metrics=metrics,
    )
    return breaker, clock


class TestTriState(UnitCase):
    """三态转换、失败窗口与半开探测限流。"""

    async def test_starts_closed_and_allows(self) -> None:
        breaker, _ = _breaker()

        assert await breaker.allow("svc") is True
        assert await breaker.state("svc") is CircuitState.CLOSED

    async def test_failures_below_threshold_stay_closed(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        clock.now = 10
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.OPEN

    async def test_single_failure_and_window_reset(self) -> None:
        breaker, clock = _breaker(threshold=2, window_ms=100)

        await breaker.record_failure("svc")
        clock.now = 200
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED
        clock.now = 299
        await breaker.record_failure("svc")
        assert await breaker.state("svc") is CircuitState.OPEN

    async def test_success_resets_failure_count(self) -> None:
        breaker, clock = _breaker(threshold=2)

        await breaker.record_failure("svc")
        await breaker.record_success("svc")
        clock.now = 10
        await breaker.record_failure("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED

    async def test_open_rejects_until_open_window_elapsed(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=30_000)

        await breaker.record_failure("svc")
        assert await breaker.state("svc") is CircuitState.OPEN
        assert await breaker.allow("svc") is False

        clock.now = 29_999
        assert await breaker.allow("svc") is False
        clock.now = 30_000
        assert await breaker.state("svc") is CircuitState.HALF_OPEN
        assert await breaker.allow("svc") is True

    async def test_half_open_probe_limit_and_rejection_branches(self) -> None:
        metrics = _RecordingMetrics()
        breaker, clock = _breaker(threshold=1, open_ms=10_000, probes=2, metrics=metrics)
        await breaker.record_failure("svc")
        assert await breaker.allow("svc") is False
        clock.now = 10_000

        assert await breaker.allow("svc") is True
        assert await breaker.allow("svc") is True
        assert await breaker.allow("svc") is False

        rejected = metrics.counter_labels("bms_circuit_breaker_rejected_total")
        assert [row.get("state") for row in rejected] == ["open", "half_open"]

    async def test_half_open_success_closes(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("svc")
        clock.now = 10_000
        await breaker.allow("svc")

        await breaker.record_success("svc")

        assert await breaker.state("svc") is CircuitState.CLOSED
        assert await breaker.allow("svc") is True

    async def test_half_open_failure_reopens_and_restarts_timer(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("svc")
        clock.now = 10_000
        await breaker.allow("svc")

        await breaker.record_failure("svc")

        assert await breaker.allow("svc") is False
        clock.now = 19_999
        assert await breaker.state("svc") is CircuitState.OPEN
        clock.now = 20_000
        assert await breaker.state("svc") is CircuitState.HALF_OPEN

    async def test_open_inflight_success_and_failure_semantics(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("svc")
        clock.now = 5_000
        await breaker.record_success("svc")
        assert await breaker.state("svc") is CircuitState.OPEN

        await breaker.record_failure("svc")
        clock.now = 14_999
        assert await breaker.allow("svc") is False
        clock.now = 15_000
        assert await breaker.state("svc") is CircuitState.HALF_OPEN

    async def test_probe_lease_timeout_reopens_and_releases_slot(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(circuit_module, "_LOGGER", logger)
        metrics = _RecordingMetrics()
        breaker, clock = _breaker(threshold=1, open_ms=1_000, probes=1, probe_timeout_ms=500, metrics=metrics)
        await breaker.record_failure("svc")
        clock.now = 1_000
        assert await breaker.allow("svc") is True
        assert await breaker.allow("svc") is False

        clock.now = 1_500
        assert await breaker.state("svc") is CircuitState.OPEN
        clock.now = 2_500
        assert await breaker.allow("svc") is True

        transitions = logger.matching("circuit_breaker_transition")
        assert [cast("Any", fields).get("to_state") for _level, fields in transitions] == [
            "open",
            "half_open",
            "open",
            "half_open",
        ]


class TestIsolationOptionsAndConfig(UnitCase):
    """按依赖隔离、阈值覆盖与配置校验。"""

    async def test_dependencies_are_isolated(self) -> None:
        breaker, clock = _breaker(threshold=1, open_ms=10_000)
        await breaker.record_failure("redis")

        assert await breaker.allow("redis") is False
        assert await breaker.allow("database") is True
        clock.now = 10_000
        assert await breaker.state("redis") is CircuitState.HALF_OPEN

    async def test_options_override_per_dependency(self) -> None:
        default_policy = _policy(threshold=2)
        override_policy = _policy(threshold=4, open_ms=5_000)
        options = CircuitBreakerOptions(
            default_policy=default_policy,
            overrides=ConcurrentStableFrozenDict({"service:slow": override_policy}),
        )
        breaker = InProcessCircuitBreaker(options=options, clock=_FakeClock())
        assert breaker.options.policy_for("service:slow") == override_policy
        assert breaker.options.policy_for("redis") == default_policy

        for _ in range(3):
            await breaker.record_failure("service:slow")
        assert await breaker.state("service:slow") is CircuitState.CLOSED
        await breaker.record_failure("service:slow")
        assert await breaker.state("service:slow") is CircuitState.OPEN
        for _ in range(2):
            await breaker.record_failure("redis")
        assert await breaker.state("redis") is CircuitState.OPEN

    def test_circuit_settings_defaults_and_overrides_from_settings(self) -> None:
        section = CircuitBreakerSettings.model_validate(
            {
                "failure_threshold": 3,
                "failure_window_seconds": 5,
                "open_seconds": 7,
                "half_open_max_calls": 2,
                "half_open_probe_timeout_seconds": 9,
                "overrides": {
                    "service:all": {
                        "failure_threshold": 4,
                        "failure_window_seconds": 6,
                        "open_seconds": 8,
                        "half_open_max_calls": 3,
                        "half_open_probe_timeout_seconds": 10,
                    },
                    "service:empty": {},
                },
            }
        )
        settings = Settings().model_copy(update={"circuit_breaker": section})
        options = CircuitBreakerOptions.from_settings(settings)

        assert options.default_policy == CircuitBreakerPolicy(
            failure_threshold=3,
            failure_window_ms=5_000,
            open_ms=7_000,
            half_open_max_calls=2,
            half_open_probe_timeout_ms=9_000,
        )
        assert options.policy_for("service:all") == CircuitBreakerPolicy(
            failure_threshold=4,
            failure_window_ms=6_000,
            open_ms=8_000,
            half_open_max_calls=3,
            half_open_probe_timeout_ms=10_000,
        )
        assert options.policy_for("service:empty") == options.default_policy

    def test_circuit_settings_validation_rejects_invalid(self) -> None:
        with pytest.raises(ValidationError):
            CircuitBreakerSettings.model_validate({"provider": "  "})
        with pytest.raises(ValidationError):
            CircuitBreakerSettings.model_validate({"failure_threshold": 0})
        with pytest.raises(ValidationError):
            CircuitBreakerSettings.model_validate({"overrides": {" ": {"failure_threshold": 2}}})
        assert CircuitBreakerSettings.model_validate({"provider": "null"}).provider == "null"

    def test_default_policy_and_options_and_clock(self) -> None:
        policy = CircuitBreakerPolicy()
        assert (policy.failure_threshold, policy.failure_window_ms, policy.open_ms) == (5, 30_000, 30_000)
        assert (policy.half_open_max_calls, policy.half_open_probe_timeout_ms) == (1, 30_000)
        options = CircuitBreakerOptions(default_policy=policy)
        assert options.policy_for("redis") == policy
        assert SystemCircuitClock().now_ms() >= 0
        breaker = InProcessCircuitBreaker()
        assert breaker.options.default_policy == policy

    def test_factory_resolves_metrics_and_builds_breaker(self) -> None:
        recording = _RecordingMetrics()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return recording

        self.monkeypatch.setattr(circuit_module, "resolve_plugin", _resolve)
        settings = Settings()
        breaker = InProcessCircuitBreakerFactory(settings).create()
        again = InProcessCircuitBreakerFactory(settings)()

        assert isinstance(breaker, InProcessCircuitBreaker)
        assert isinstance(again, InProcessCircuitBreaker)
        assert breaker.metrics is recording
        assert list(recorded) == [
            ("metrics", settings.metrics.provider, BaseMetrics.contract_version),
            ("metrics", settings.metrics.provider, BaseMetrics.contract_version),
        ]

    def test_plugin_registry_resolves_in_process_and_rejects_unknown(self) -> None:
        def _resolve_metrics(*_args: object, **_kwargs: object) -> object:
            return _RecordingMetrics()

        self.monkeypatch.setattr(circuit_module, "resolve_plugin", _resolve_metrics)
        registry = PluginRegistry()
        registry.register("circuit_breaker", "in_process", InProcessCircuitBreakerFactory(Settings()))
        resolved = registry.resolve(
            "circuit_breaker",
            "in_process",
            expected_version=BaseCircuitBreaker.contract_version,
        )
        assert isinstance(resolved, InProcessCircuitBreaker)
        with pytest.raises(PluginError, match="未注册"):
            registry.resolve(
                "circuit_breaker",
                "unknown",
                expected_version=BaseCircuitBreaker.contract_version,
            )


class TestMetricsAndLogs(UnitCase):
    """指标登记 / 渲染 / 异常不阻断 / 日志分级与脱敏。"""

    async def test_transition_and_state_metrics_and_prometheus_render(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(circuit_module, "_LOGGER", logger)
        metrics = PrometheusMetrics("platform")
        breaker, clock = _breaker(threshold=1, open_ms=1_000, probes=1, metrics=metrics)

        assert await breaker.allow("external_api") is True
        await breaker.record_failure("external_api")
        clock.now = 1_000
        assert await breaker.allow("external_api") is True
        await breaker.record_success("external_api")
        await breaker.record_failure("external_api")
        clock.now = 2_000
        assert await breaker.allow("external_api") is True
        assert await breaker.allow("external_api") is False

        body, content_type = metrics.render() or (b"", "")
        text = body.decode("utf-8")
        assert "text/plain" in content_type
        assert f"HELP bms_circuit_breaker_state {METRIC_DOCS['bms_circuit_breaker_state']}" in text
        assert (
            f"HELP bms_circuit_breaker_transition_total {METRIC_DOCS['bms_circuit_breaker_transition_total']}" in text
        )
        assert f"HELP bms_circuit_breaker_rejected_total {METRIC_DOCS['bms_circuit_breaker_rejected_total']}" in text
        assert 'bms_circuit_breaker_state{dependency="external_api",service="platform",state="half_open"} 1.0' in text
        assert (
            'bms_circuit_breaker_transition_total{dependency="external_api",from="closed",service="platform",to="open"}'
            " 2.0" in text
        )
        assert (
            'bms_circuit_breaker_rejected_total{dependency="external_api",service="platform",state="half_open"} 1.0'
            in text
        )

        transitions = logger.matching("circuit_breaker_transition")
        assert transitions[0][0] == "warning"
        assert transitions[1][0] == "info"
        assert transitions[2][0] == "info"
        fields = cast("Any", transitions[0][1])
        assert dict(fields) == {"dependency": "external_api", "from_state": "closed", "to_state": "open"}
        text_logs = logger.all_text()
        assert "url" not in text_logs.lower() and "token" not in text_logs.lower()

    async def test_metrics_none_and_failing_metrics_do_not_break(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(circuit_module, "_LOGGER", logger)
        no_metrics, clock = _breaker(threshold=1, open_ms=1_000, metrics=None)
        assert no_metrics.metrics is None
        await no_metrics.record_failure("svc")
        clock.now = 1_000
        assert await no_metrics.allow("svc") is True

        boom, boom_clock = _breaker(threshold=1, open_ms=1_000, metrics=_BoomMetrics())
        assert await boom.allow("svc") is True
        await boom.record_failure("svc")
        boom_clock.now = 1_000
        assert await boom.allow("svc") is True
        await boom.record_success("svc")
        await boom.record_failure("svc")
        assert await boom.allow("svc") is False
        errors = logger.matching("circuit_metric_error")
        assert errors and all(level == "warning" for level, _fields in errors)
        error_fields = cast("Any", errors[0][1])
        assert dict(error_fields) == {"dependency": "svc", "error_type": "RuntimeError"}

    async def test_recording_metrics_counter_labels(self) -> None:
        recording = _RecordingMetrics()
        breaker, clock = _breaker(threshold=1, open_ms=1_000, probes=1, metrics=recording)
        await breaker.record_failure("redis")
        clock.now = 1_000
        await breaker.allow("redis")
        await breaker.allow("redis")
        await breaker.record_success("redis")

        transitions = recording.counter_labels("bms_circuit_breaker_transition_total")
        assert dict(transitions[0]) == {"dependency": "redis", "from": "closed", "to": "open"}
        assert dict(transitions[2]) == {"dependency": "redis", "from": "half_open", "to": "closed"}
        rejected = recording.counter_labels("bms_circuit_breaker_rejected_total")
        assert [row.get("state") for row in rejected] == ["half_open"]
        gauges = recording.gauge_values("bms_circuit_breaker_state", "redis")
        assert gauges == ConcurrentStableDict({"closed": 1.0, "open": 0.0, "half_open": 0.0})
