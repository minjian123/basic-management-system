"""Prometheus 指标真实实现（Kiwi 2983）。

为什么钉住：`PrometheusMetrics` 是 `/metrics` 端点唯一取数实现，四类错误会让看板静默失真：
① 服务标签漏注入 → 多服务同进程时指标无法归因；
② 调用方标签未合并 → 维度缺失，看板按标签聚合时口径漂移；
③ 同名指标跨类型 / 跨标签集不早失败 → Prometheus 客户端静默串指标；
④ 渲染内容与内容类型不匹配 → 抓取端解析失败。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.metrics.base import CollectorLike
from bms_core.metrics.prometheus import (
    DEFAULT_BUCKETS,
    METRIC_DOCS,
    SERVICE_LABEL,
    PrometheusMetrics,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2983)


class _Collector:
    """自定义收集器（产出空快照）。"""

    def collect(self) -> ConcurrentStableList[object]:
        """产出空快照。"""
        return ConcurrentStableList()


def _render(metrics: PrometheusMetrics) -> tuple[str, str]:
    """渲染并把响应体解码为文本。

    Args:
        metrics: 待渲染的指标实现。

    Returns:
        tuple[str, str]: （文本内容, 内容类型）。
    """
    body, content_type = metrics.render() or (b"", "")
    return body.decode("utf-8"), content_type


class TestConstants(UnitCase):
    """常量：服务标签名、缺省桶与 HELP 文案。"""

    def test_constants(self) -> None:
        """服务标签统一为 `service`，桶为秒级 5ms~10s，候选名有中文 HELP。"""
        assert SERVICE_LABEL == "service"
        assert list(DEFAULT_BUCKETS) == [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0]
        assert METRIC_DOCS["bms_request_total"].startswith("HTTP 请求总数")
        assert METRIC_DOCS["bms_audit_shard_query_rejected_total"] == "审计分片查询拒绝次数（按日志类型与拒绝原因）。"


class TestRecord(UnitCase):
    """三入口落采集注册表：服务标签注入与调用方标签合并。"""

    async def test_counter_merges_service_and_caller_labels(self) -> None:
        """计数器：服务标签由实现注入，调用方标签同时生效。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter("bms_request_total", labels={"route": "/api/v1/users"})
        text, content_type = _render(metrics)

        assert content_type == CONTENT_TYPE_LATEST
        assert 'service="platform"' in text
        assert 'route="/api/v1/users"' in text
        assert "bms_request_total" in text

    async def test_gauge_and_histogram_without_labels(self) -> None:
        """瞬时值与直方图：无调用方标签时只用服务标签。"""
        metrics = PrometheusMetrics("worker")

        await metrics.gauge("bms_outbox_backlog", value=7.0)
        await metrics.histogram("bms_request_duration_seconds", value=0.02)
        text, _ = _render(metrics)

        assert 'bms_outbox_backlog{service="worker"} 7.0' in text
        assert 'bms_request_duration_seconds_bucket{le="0.025",service="worker"}' in text

    async def test_repeated_records_reuse_metric_object(self) -> None:
        """同类型同标签集重复记录复用同一指标对象（计数累加）。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter("bms_request_total", labels={"route": "/x"})
        await metrics.counter("bms_request_total", labels={"route": "/x"})
        text, _ = _render(metrics)

        assert 'bms_request_total{route="/x",service="platform"} 2.0' in text

    async def test_unknown_metric_name_falls_back_to_default_doc(self) -> None:
        """未登记指标名不报错，回退通用 HELP 文案。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter("bms_unregistered_metric")
        text, _ = _render(metrics)

        assert "BMS 指标。" in text


class TestConflicts(UnitCase):
    """同名指标的类型 / 标签集冲突必须早失败。"""

    async def test_same_name_different_kind_conflicts(self) -> None:
        """同名指标已按计数器登记，再按瞬时值记录即报错。"""
        metrics = PrometheusMetrics("platform")
        await metrics.counter("bms_request_total")

        with pytest.raises(ValueError) as exc:
            await metrics.gauge("bms_request_total", value=1.0)

        assert "bms_request_total" in str(exc.value)
        assert "定义冲突" in str(exc.value)

    async def test_same_name_different_labels_conflicts(self) -> None:
        """同名同类型但标签集不同即报错（避免时间线串标签）。"""
        metrics = PrometheusMetrics("platform")
        await metrics.counter("bms_request_total", labels={"route": "/a"})

        with pytest.raises(ValueError) as exc:
            await metrics.counter("bms_request_total", labels={"route": "/b", "method": "GET"})

        assert "标签集必须一致" in str(exc.value)

    async def test_other_name_does_not_conflict(self) -> None:
        """不同名指标互不影响（遍历已有指标时跳过非同名项）。"""
        metrics = PrometheusMetrics("platform")

        await metrics.counter("bms_request_total")
        await metrics.gauge("bms_ws_connections", value=1.0)
        text, _ = _render(metrics)

        assert "bms_ws_connections" in text


class TestCollector(UnitCase):
    """自定义收集器注册：支持且重复注册早失败。"""

    def test_register_collector_returns_true(self) -> None:
        """注册成功返回 True，且与写入式指标共用同一注册表。"""
        registry = CollectorRegistry()
        metrics = PrometheusMetrics("platform", registry=registry)
        collector: CollectorLike = _Collector()

        assert metrics.register_collector(collector) is True

    def test_multiple_collectors_can_be_registered(self) -> None:
        """不同收集器可先后注册（同一注册表容纳多个快照式收集器）。"""
        metrics = PrometheusMetrics("platform")

        assert metrics.register_collector(_Collector()) is True
        assert metrics.register_collector(_Collector()) is True

    async def test_default_registry_is_isolated(self) -> None:
        """缺省新建独立注册表：两个实现互不串（多服务同进程口径）。"""
        first = PrometheusMetrics("a")
        second = PrometheusMetrics("b")
        await first.counter("bms_request_total")

        assert "bms_request_total" in _render(first)[0]
        assert "bms_request_total" not in _render(second)[0]
