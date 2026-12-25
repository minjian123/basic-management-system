"""审计链路指标记录（Kiwi 3003）。

为什么钉住：审计指标是「链是否还在推进」的唯一外部信号，三处错了会让告警失灵：
① 指标器缺失时空操作（观测面不得改变业务结果）；
② 消费时延负数按 0（时钟回拨不得打出负时延）；
③ 链校验只有断裂才累加计数（完整时累加会天天误告警），次月分片就绪落瞬时值。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.audit.observability import (
    GLOBAL_TENANT_LABEL,
    METRIC_AUDIT_LAG,
    METRIC_AUDIT_WRITE,
    METRIC_CHAIN_BROKEN,
    METRIC_CHAIN_VALID,
    METRIC_SHARD_NEXT_MONTH_READY,
    METRIC_SHARD_QUERY_REJECTED,
    record_audit_write,
    record_chain_verify,
    record_shard_query_rejected,
    record_shard_readiness,
)
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.metrics.base import METRIC_NAMES, BaseMetrics, MetricLabels
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3003)


class _RecordingMetrics(BaseMetrics):
    """指标器替身：记录计数 / 瞬时值 / 直方图（业务端口替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, ConcurrentStableFrozenDict[str, str]]] = ConcurrentStableList()
        self.gauges: ConcurrentStableList[tuple[str, float, ConcurrentStableFrozenDict[str, str]]] = (
            ConcurrentStableList()
        )
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableFrozenDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        del value
        self.counters.add((name, ConcurrentStableFrozenDict(labels or {})))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        self.gauges.add((name, value, ConcurrentStableFrozenDict(labels or {})))

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图。"""
        self.histograms.add((name, value, ConcurrentStableFrozenDict(labels or {})))


class TestConstants(UnitCase):
    """指标名常量与无租户标签。"""

    def test_metric_names(self) -> None:
        """指标名与架构「指标采集」同源（`bms_audit_` 前缀）。"""
        assert METRIC_AUDIT_WRITE.startswith("bms_audit_")
        assert METRIC_AUDIT_LAG == "bms_audit_consume_lag_seconds"
        assert METRIC_CHAIN_VALID == "bms_audit_chain_valid"
        assert METRIC_CHAIN_BROKEN == "bms_audit_chain_broken_total"
        assert METRIC_SHARD_NEXT_MONTH_READY == "bms_audit_shard_next_month_ready"
        assert METRIC_SHARD_QUERY_REJECTED == "bms_audit_shard_query_rejected_total"
        assert METRIC_SHARD_QUERY_REJECTED in METRIC_NAMES
        assert GLOBAL_TENANT_LABEL == "global"


class TestWithoutMetrics(UnitCase):
    """指标器缺失：三个记录函数都空操作。"""

    async def test_all_recorders_are_noop(self) -> None:
        """无指标器时不抛错、不产生任何记录。"""
        await record_audit_write(None, log_type="operation", tenant=GLOBAL_TENANT_LABEL, lag_seconds=1.0)
        await record_chain_verify(None, log_type="operation", valid=False)
        await record_shard_readiness(None, log_type="operation", ready=False)
        await record_shard_query_rejected(None, log_type="open", reason="missing_shard_key")


class TestWithMetrics(UnitCase):
    """有指标器：计数 / 瞬时值 / 直方图的取值口径。"""

    async def test_audit_write_records_counter_and_lag(self) -> None:
        """写入落计数与消费时延（标签按日志类型与租户）。"""
        metrics = _RecordingMetrics()

        await record_audit_write(metrics, log_type="operation", tenant="10086", lag_seconds=0.25)

        assert list(metrics.counters) == [(METRIC_AUDIT_WRITE, {"log_type": "operation", "tenant": "10086"})]
        assert list(metrics.histograms) == [(METRIC_AUDIT_LAG, 0.25, {"log_type": "operation"})]

    async def test_negative_lag_is_clamped_to_zero(self) -> None:
        """时钟回拨导致的负时延按 0 记。"""
        metrics = _RecordingMetrics()

        await record_audit_write(metrics, log_type="login", tenant=GLOBAL_TENANT_LABEL, lag_seconds=-5.0)

        assert metrics.histograms[0][1] == 0.0

    async def test_chain_valid_only_records_gauge(self) -> None:
        """链完整：只落瞬时值 1，不累加断裂计数。"""
        metrics = _RecordingMetrics()

        await record_chain_verify(metrics, log_type="data_audit", valid=True)

        assert list(metrics.gauges) == [(METRIC_CHAIN_VALID, 1.0, {"log_type": "data_audit"})]
        assert list(metrics.counters) == []

    async def test_chain_broken_records_gauge_and_counter(self) -> None:
        """链断裂：瞬时值 0 且断裂计数 +1。"""
        metrics = _RecordingMetrics()

        await record_chain_verify(metrics, log_type="data_audit", valid=False)

        assert list(metrics.gauges) == [(METRIC_CHAIN_VALID, 0.0, {"log_type": "data_audit"})]
        assert list(metrics.counters) == [(METRIC_CHAIN_BROKEN, {"log_type": "data_audit"})]

    async def test_shard_readiness_both_states(self) -> None:
        """次月分片就绪落瞬时值 1 / 0。"""
        metrics = _RecordingMetrics()

        await record_shard_readiness(metrics, log_type="operation", ready=True)
        await record_shard_readiness(metrics, log_type="operation", ready=False)

        assert [item[1] for item in metrics.gauges] == [1.0, 0.0]

    async def test_shard_query_rejected_records_bounded_counter(self) -> None:
        """分片查询拒绝落计数，标签仅日志类型与拒绝原因。"""
        metrics = _RecordingMetrics()

        await record_shard_query_rejected(metrics, log_type="open", reason="invalid_tenant")

        assert list(metrics.counters) == [
            (METRIC_SHARD_QUERY_REJECTED, {"log_type": "open", "reason": "invalid_tenant"})
        ]
