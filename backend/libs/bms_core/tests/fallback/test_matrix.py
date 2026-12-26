"""真实熔断器与降级策略（Kiwi 3661）：降级矩阵配置 / 异常匹配 / fail-closed / 指标日志。

为什么钉住：降级矩阵只返回动作、不接管调用链；未知 / 未配置依赖与受保护依赖必须 fail-closed，
异常类型匹配按 MRO 可预期，配置错误必须在启动期暴露，指标异常不阻断业务且日志不泄露异常原文。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import FallbackSettings, Settings
from bms_core.core.exceptions import ConfigError, PluginError
from bms_core.core.plugin import PluginRegistry
from bms_core.fallback import matrix as fallback_module
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.fallback.matrix import (
    DEFAULT_FALLBACK_ACTIONS,
    DEFAULT_PROTECTED_DEPENDENCIES,
    FallbackMatrixOptions,
    FallbackRule,
    MatrixFallbackFactory,
    MatrixFallbackPolicy,
)
from bms_core.fallback.null import NullFallbackPolicy
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3661)


class ConnectError(httpx.ConnectError):
    """精确类名匹配异常替身。"""


class _ParentFailure(TimeoutError):
    """父类异常（测试 MRO 匹配）。"""


class _ChildFailure(_ParentFailure):
    """子类异常（测试 MRO 匹配）。"""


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
    """记录型指标替身（计数留存标签与值）。"""

    plugin_name = "recording_fallback"
    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        self.counters.add((name, value, labels))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值（本域未使用）。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图（本域未使用）。"""
        del name, value, labels

    def actions(self) -> ConcurrentStableList[ConcurrentStableDict[str, str]]:
        """取动作计数标签集序列。"""
        rows: ConcurrentStableList[ConcurrentStableDict[str, str]] = ConcurrentStableList()
        for name, _value, labels in self.counters:
            if name == "bms_fallback_action_total" and labels is not None:
                rows.add(ConcurrentStableDict(dict(labels)))
        return rows


class _BoomMetrics(BaseMetrics):
    """计数抛异常的指标替身。"""

    plugin_name = "boom_fallback"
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


def _frozen_rules(mapping: ConcurrentStableDict[str, FallbackRule]) -> ConcurrentStableFrozenDict[str, FallbackRule]:
    """把规则映射冻结为值对象字段。"""
    return ConcurrentStableFrozenDict({key: value for key, value in mapping.items()})


class TestMatrixDefaultsAndResolution(UnitCase):
    """内置默认映射、规则覆盖与异常 MRO 匹配。"""

    async def test_builtin_defaults_and_unknown_dependency(self) -> None:
        policy = MatrixFallbackPolicy()

        assert list(DEFAULT_FALLBACK_ACTIONS.items()) == [
            ("redis", FallbackAction.DEGRADE),
            ("msg", FallbackAction.DEGRADE),
            ("elasticsearch", FallbackAction.DEGRADE),
        ]
        assert list(DEFAULT_PROTECTED_DEPENDENCIES) == ["database", "minio", "mail_sms", "external_api"]
        assert await policy.resolve("redis") is FallbackAction.DEGRADE
        assert await policy.resolve("msg") is FallbackAction.DEGRADE
        assert await policy.resolve("elasticsearch") is FallbackAction.DEGRADE
        assert await policy.resolve("database") is FallbackAction.RAISE
        assert await policy.resolve("service:platform") is FallbackAction.RAISE
        assert await policy.resolve("unknown_dep") is FallbackAction.RAISE
        assert policy.metrics is None
        assert policy.options.default_action is FallbackAction.RAISE

    async def test_rules_override_and_exception_mro(self) -> None:
        rules: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {
                "service:platform": FallbackRule(
                    action=FallbackAction.SKIP,
                    exceptions=ConcurrentStableFrozenDict(
                        {
                            "TimeoutError": FallbackAction.DEFAULT,
                            "ConnectError": FallbackAction.DEGRADE,
                        }
                    ),
                ),
                "service:exact": FallbackRule(action=FallbackAction.DEFAULT),
            }
        )
        policy = MatrixFallbackPolicy(options=FallbackMatrixOptions(rules=_frozen_rules(rules)))

        assert await policy.resolve("service:platform") is FallbackAction.SKIP
        assert await policy.resolve("service:platform", exc=_ChildFailure("secret")) is FallbackAction.DEFAULT
        assert await policy.resolve("service:platform", exc=TimeoutError("secret")) is FallbackAction.DEFAULT
        assert await policy.resolve("service:platform", exc=ConnectError("secret")) is FallbackAction.DEGRADE
        assert await policy.resolve("service:platform", exc=ValueError("secret")) is FallbackAction.SKIP
        assert await policy.resolve("service:exact", exc=RuntimeError("secret")) is FallbackAction.DEFAULT
        # 无规则依赖忽略异常类型，仍走内置映射 / 默认动作。
        assert await policy.resolve("redis", exc=ValueError("secret")) is FallbackAction.DEGRADE
        assert await policy.resolve("unknown_dep", exc=ValueError("secret")) is FallbackAction.RAISE


class TestMatrixOptionsValidation(UnitCase):
    """fail-closed 保护与配置校验。"""

    def test_protected_dependency_rules_must_be_raise(self) -> None:
        with pytest.raises(ConfigError, match="default_action"):
            FallbackMatrixOptions(default_action=FallbackAction.SKIP)
        blank_protected: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet([""])
        with pytest.raises(ConfigError, match="受保护依赖不得为空串"):
            FallbackMatrixOptions(protected_dependencies=blank_protected)
        blank_rule: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict({" ": FallbackRule()})
        with pytest.raises(ConfigError, match="规则依赖标识不得为空"):
            FallbackMatrixOptions(rules=_frozen_rules(blank_rule))
        blank_exception: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {"redis": FallbackRule(exceptions=ConcurrentStableFrozenDict({" ": FallbackAction.RAISE}))}
        )
        with pytest.raises(ConfigError, match="异常类名不得为空"):
            FallbackMatrixOptions(rules=_frozen_rules(blank_exception))
        bad_action: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {"database": FallbackRule(action=FallbackAction.DEFAULT)}
        )
        with pytest.raises(ConfigError, match="不得配置非 raise 动作"):
            FallbackMatrixOptions(rules=_frozen_rules(bad_action))
        bad_exception: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {
                "database": FallbackRule(
                    action=FallbackAction.RAISE,
                    exceptions=ConcurrentStableFrozenDict({"ConnectError": FallbackAction.DEGRADE}),
                )
            }
        )
        with pytest.raises(ConfigError, match="异常 ConnectError"):
            FallbackMatrixOptions(rules=_frozen_rules(bad_exception))

        allowed: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {
                "database": FallbackRule(
                    action=FallbackAction.RAISE,
                    exceptions=ConcurrentStableFrozenDict({"ConnectError": FallbackAction.RAISE}),
                )
            }
        )
        options = FallbackMatrixOptions(rules=_frozen_rules(allowed))
        assert options.rules.get("database") is not None

    def test_settings_parse_and_from_settings(self) -> None:
        section = FallbackSettings.model_validate(
            {
                "rules": {
                    "service:msg": {
                        "action": "skip",
                        "exceptions": {"ConnectError": "degrade"},
                    }
                },
                "extra_protected_dependencies": ["custom_sensitive"],
            }
        )
        settings = Settings().model_copy(update={"fallback": section})
        options = FallbackMatrixOptions.from_settings(settings)

        rule = options.rules.get("service:msg")
        assert rule is not None
        assert rule.action is FallbackAction.SKIP
        assert rule.exceptions.get("ConnectError") is FallbackAction.DEGRADE
        assert "custom_sensitive" in options.protected_dependencies
        assert "database" in options.protected_dependencies
        assert FallbackAction(section.default_action) is FallbackAction.RAISE

    def test_from_settings_rejects_protected_non_raise(self) -> None:
        section = FallbackSettings.model_validate({"rules": {"database": {"action": "skip"}}})
        settings = Settings().model_copy(update={"fallback": section})
        with pytest.raises(ConfigError, match="受保护依赖 database"):
            FallbackMatrixOptions.from_settings(settings)

    def test_settings_validation_rejects_invalid(self) -> None:
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"provider": "  "})
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"default_action": "skip"})
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"rules": {" ": {"action": "raise"}}})
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"extra_protected_dependencies": [" "]})
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"rules": {"redis": {"exceptions": {"ConnectError": "raise"}}}})
        with pytest.raises(ValidationError):
            FallbackSettings.model_validate({"rules": {"redis": {"action": "degrade", "exceptions": {" ": "raise"}}}})

    def test_defaults_and_null_fallback(self) -> None:
        settings = FallbackSettings()
        assert settings.provider == "matrix"
        assert settings.default_action == "raise"
        assert list(settings.extra_protected_dependencies) == []
        assert settings.rules == ConcurrentStableDict()

    async def test_null_fallback_returns_raise(self) -> None:
        null = NullFallbackPolicy()
        assert await null.resolve("redis") is FallbackAction.RAISE
        assert await null.resolve("database", exc=RuntimeError("x")) is FallbackAction.RAISE


class TestMatrixObservabilityAndFactory(UnitCase):
    """指标 / 日志脱敏 / 指标异常不阻断 / 工厂装配。"""

    async def test_metrics_and_logs_levels_and_redaction(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(fallback_module, "_LOGGER", logger)
        metrics = PrometheusMetrics("platform")
        rules: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict(
            {"service:platform": FallbackRule(action=FallbackAction.SKIP)}
        )
        policy = MatrixFallbackPolicy(options=FallbackMatrixOptions(rules=_frozen_rules(rules)), metrics=metrics)

        assert await policy.resolve("service:platform") is FallbackAction.SKIP
        assert await policy.resolve("redis", exc=TimeoutError("secret-token")) is FallbackAction.DEGRADE
        assert await policy.resolve("database") is FallbackAction.RAISE

        events = logger.matching("fallback_action")
        assert [level for level, _fields in events] == ["warning", "warning", "info"]
        skip_fields = cast("Any", events[0][1])
        assert dict(skip_fields) == {"dependency": "service:platform", "action": "skip", "error_type": ""}
        degrade_fields = cast("Any", events[1][1])
        assert dict(degrade_fields) == {
            "dependency": "redis",
            "action": "degrade",
            "error_type": "TimeoutError",
        }
        assert "secret-token" not in logger.all_text()

        body, _content_type = metrics.render() or (b"", b"")
        text = body.decode("utf-8")
        assert f"HELP bms_fallback_action_total {METRIC_DOCS['bms_fallback_action_total']}" in text
        assert 'bms_fallback_action_total{action="skip",dependency="service:platform",service="platform"} 1.0' in text

    async def test_recording_and_failing_metrics(self) -> None:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(fallback_module, "_LOGGER", logger)
        recording = _RecordingMetrics()
        policy = MatrixFallbackPolicy(metrics=recording)
        await policy.resolve("redis")
        await policy.resolve("database")
        rows = recording.actions()
        assert dict(rows[0]) == {"dependency": "redis", "action": "degrade"}
        assert dict(rows[1]) == {"dependency": "database", "action": "raise"}

        boom = MatrixFallbackPolicy(metrics=_BoomMetrics())
        assert await boom.resolve("redis") is FallbackAction.DEGRADE
        errors = logger.matching("fallback_metric_error")
        assert errors and errors[0][0] == "warning"
        fields = cast("Any", errors[0][1])
        assert dict(fields) == {"dependency": "redis", "error_type": "RuntimeError"}

    def test_factory_resolves_metrics_and_builds_policy(self) -> None:
        recording = _RecordingMetrics()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return recording

        self.monkeypatch.setattr(fallback_module, "resolve_plugin", _resolve)
        settings = Settings()
        policy = MatrixFallbackFactory(settings).create()
        again = MatrixFallbackFactory(settings)()

        assert isinstance(policy, MatrixFallbackPolicy)
        assert isinstance(again, MatrixFallbackPolicy)
        assert policy.metrics is recording
        assert list(recorded) == [
            ("metrics", settings.metrics.provider, BaseMetrics.contract_version),
            ("metrics", settings.metrics.provider, BaseMetrics.contract_version),
        ]

    def test_factory_rejects_protected_override(self) -> None:
        fallback_section = FallbackSettings.model_validate({"rules": {"database": {"action": "degrade"}}})
        settings = Settings().model_copy(update={"fallback": fallback_section})

        def _resolve_metrics(*_args: object, **_kwargs: object) -> object:
            return _RecordingMetrics()

        self.monkeypatch.setattr(fallback_module, "resolve_plugin", _resolve_metrics)
        with pytest.raises(ConfigError, match="受保护依赖 database"):
            MatrixFallbackFactory(settings).create()
        protected: ConcurrentStableSet[str] = ConcurrentStableSet(DEFAULT_PROTECTED_DEPENDENCIES)
        assert "database" in protected

    def test_plugin_registry_resolves_matrix_and_rejects_unknown(self) -> None:
        def _resolve_metrics(*_args: object, **_kwargs: object) -> object:
            return _RecordingMetrics()

        self.monkeypatch.setattr(fallback_module, "resolve_plugin", _resolve_metrics)
        registry = PluginRegistry()
        registry.register("fallback", "matrix", MatrixFallbackFactory(Settings()))
        resolved = registry.resolve(
            "fallback",
            "matrix",
            expected_version=BaseFallbackPolicy.contract_version,
        )
        assert isinstance(resolved, MatrixFallbackPolicy)
        with pytest.raises(PluginError, match="未注册"):
            registry.resolve(
                "fallback",
                "unknown",
                expected_version=BaseFallbackPolicy.contract_version,
            )
