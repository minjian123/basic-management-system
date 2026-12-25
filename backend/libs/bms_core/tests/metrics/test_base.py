"""指标契约与提供者（Kiwi 2981）。

为什么钉住：`BaseMetrics` 是全部指标实现的唯一契约面——指标类型清单与候选指标名清单是运维看板与
告警规则的取值来源，默认渲染 / 默认不支持自定义收集器是「占位实现不改也能跑」的前提，
提供者按配置解析并传契约版本是装配期解析的唯一入口。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.fallback import base as fallback_base
from bms_core.metrics import base as metrics_base
from bms_core.metrics.base import (
    DEPENDENCIES,
    METRIC_KINDS,
    METRIC_NAMES,
    BaseMetrics,
    CollectorLike,
    MetricLabels,
    get_metrics,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2981)


class _MinimalMetrics(BaseMetrics):
    """最小可实例化实现：三入口空操作（只用于验证契约默认行为）。"""

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """空操作。"""

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """空操作。"""

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """空操作。"""


class _Collector:
    """自定义收集器最小实现（只满足 `collect()` 结构）。"""

    def __init__(self) -> None:
        self.calls = 0

    def collect(self) -> ConcurrentStableList[object]:
        """产出空快照。"""
        self.calls += 1
        return ConcurrentStableList()


class TestConstants(UnitCase):
    """指标类型、候选指标名与依赖标识清单。"""

    def test_metric_kinds_are_three(self) -> None:
        """三类指标与 Prometheus 三种类型一一对应。"""
        assert list(METRIC_KINDS) == ["counter", "gauge", "histogram"]

    def test_metric_names_are_prefixed_and_registered(self) -> None:
        """候选指标名统一前缀，且覆盖请求量 / 依赖状态 / 审计链 / 跨服务事务。"""
        assert all(name.startswith("bms_") for name in METRIC_NAMES)
        assert "bms_request_total" in METRIC_NAMES
        assert "bms_audit_chain_valid" in METRIC_NAMES
        assert "bms_audit_shard_query_rejected_total" in METRIC_NAMES
        assert "bms_txn_global_total" in METRIC_NAMES

    def test_dependencies_are_single_sourced_from_fallback(self) -> None:
        """依赖标识单向复用降级域（同一对象，不复制清单）。"""
        assert DEPENDENCIES is fallback_base.DEPENDENCIES


class TestContract(UnitCase):
    """契约默认行为：抽象性、插件身份、默认渲染与收集器注册。"""

    def test_contract_is_abstract(self) -> None:
        """三入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseMetrics)()

    def test_plugin_identity(self) -> None:
        """契约键与插件键一致，占位实现名为 null。"""
        assert BaseMetrics.key == "metrics"
        assert BaseMetrics.plugin_key == "metrics"
        assert BaseMetrics.plugin_name == "null"
        assert BaseMetrics.contract_version

    def test_default_render_is_none(self) -> None:
        """默认不暴露渲染内容（占位实现按不支持处理）。"""
        assert _MinimalMetrics().render() is None

    def test_default_collector_registration_is_unsupported(self) -> None:
        """默认不支持自定义收集器（返回 False，不抛错）。"""
        collector: CollectorLike = _Collector()

        assert _MinimalMetrics().register_collector(collector) is False


class TestProvider(UnitCase):
    """依赖注入提供者：按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        """取应用装配的指标器，并按契约版本校验。"""
        sentinel = SimpleNamespace(name="metrics")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(metrics_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_metrics(cast("Any", request)) is sentinel
        assert list(calls) == [("metrics", settings.metrics.provider, BaseMetrics.contract_version)]
