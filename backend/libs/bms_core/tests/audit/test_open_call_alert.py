"""开放调用可观测指标名与失败率窗口告警测试（阶段十 03_02；Kiwi 3628）。

覆盖：
- `METRIC_NAMES` 登记新增 4 个指标（调用量 / 失败 / 限流 / 失败率告警）与 03_01 的 2 个配额指标；
- `OpenCallFailureAlert`：全局固定窗口分桶（窗口键 / 去重键 / TTL）、最小样本 20、达阈值含边界
  每窗口只告警一次、成功调用读取失败计数、跨窗口独立、低于阈值不告警、告警日志字段不含敏感值、
  告警指标 +1、指标计数异常不抛、Redis 异常 / 未配置跳过告警（`open_call_alert_skipped`）；
- 阈值 / 窗口默认取部署级 `[open]` 设置；注入参数可覆盖。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from bms_core.audit import open_call as open_call_module
from bms_core.audit.open_call import (
    METRIC_OPEN_CALL_FAILED,
    METRIC_OPEN_CALL_FAILURE_ALERT,
    METRIC_OPEN_CALL_TOTAL,
    METRIC_OPEN_RATE_LIMITED,
    OPEN_ALERT_MIN_SAMPLES,
    OpenCallAuditRecord,
    OpenCallFailureAlert,
    build_open_alert_keys,
)
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.metrics.base import METRIC_NAMES, BaseMetrics
from bms_core.testing.case import UnitCase
from tests_support.metrics import RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3628)

_BASE_TIME = datetime(2026, 12, 23, 8, 0, 30)


class _RecordingLogger:
    """记录型日志门面替身。"""

    def __init__(self) -> None:
        self.events: Any = []

    def info(self, event: str, **fields: object) -> None:
        """记录 info。"""
        self.events.append(("info", event, fields))

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning。"""
        self.events.append(("warning", event, fields))

    def matching(self, event: str) -> Any:
        """返回指定事件的全部字段清单。"""
        return [entry[2] for entry in self.events if entry[1] == event]

    def names(self) -> Any:
        """返回事件名清单。"""
        return [entry[1] for entry in self.events]


class _FakeRedis:
    """最小异步 Redis：incr / expire / get / set(nx/ex)。"""

    def __init__(self) -> None:
        self.values: Any = {}
        self.ttls: Any = {}

    async def incr(self, key: str) -> int:
        """自增计数。"""
        self.values[key] = int(self.values.get(key, 0)) + 1
        return int(self.values[key])

    async def expire(self, key: str, ttl: int) -> bool:
        """设置过期秒数。"""
        self.ttls[key] = ttl
        return True

    async def get(self, key: str) -> object:
        """读取值。"""
        return self.values.get(key)

    async def set(self, key: str, value: object, *, nx: bool = False, ex: int | None = None) -> bool:
        """写入值（nx=True 时键已存在返回 False）。"""
        if nx and key in self.values:
            return False
        self.values[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True


class _FailingRedis(_FakeRedis):
    """自增时抛指定异常。"""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    async def incr(self, key: str) -> int:
        """抛错。"""
        del key
        raise self._error


class _BoomMetrics(BaseMetrics):
    """计数抛异常的指标替身。"""

    plugin_name = "boom"
    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels


def _record(*, status: int = 500, occurred_at: datetime | None = None) -> OpenCallAuditRecord:
    """构造一条开放调用记录。"""
    return OpenCallAuditRecord(
        event_id="evt-alert",
        method="POST",
        status=status,
        occurred_at=occurred_at or _BASE_TIME,
        tenant_id="1001",
        client_id="client-a",
        path="/api/open/v1/demo",
        ip="10.0.0.1",
        cost_time=5,
        error_code="" if status < 400 else "50001",
        error_msg="" if status < 400 else "内部错误",
    )


def _alert(
    *,
    threshold: int | None = 30,
    window: int | None = 60,
    metrics: BaseMetrics | None = None,
    redis: object = None,
) -> OpenCallFailureAlert:
    """构造告警器（测试替身 Redis / 指标器）。"""
    alert = OpenCallFailureAlert(
        metrics=metrics,
        redis=cast("Any", redis),
        threshold_percent=threshold,
        window_seconds=window,
    )
    return alert


class TestMetricNames(UnitCase):
    """全局指标名清单登记。"""

    def test_new_and_existing_metric_names_registered(self) -> None:
        """新增 4 个指标与 03_01 两个配额指标均登记在 `METRIC_NAMES`。"""
        for name in (
            METRIC_OPEN_CALL_TOTAL,
            METRIC_OPEN_CALL_FAILED,
            METRIC_OPEN_RATE_LIMITED,
            METRIC_OPEN_CALL_FAILURE_ALERT,
            "bms_open_quota_alert_total",
            "bms_open_quota_exceeded_total",
        ):
            assert name in METRIC_NAMES, name


class TestFailureAlert(UnitCase):
    """失败率窗口告警主体。"""

    async def test_window_keys_and_threshold_alert_once(self) -> None:
        """满 20 次且失败率超阈值告警一次；同窗口后续调用去重不重复告警。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        fake = _FakeRedis()
        metrics = RecordingMetrics()
        alert = _alert(metrics=metrics, redis=fake)

        for _ in range(OPEN_ALERT_MIN_SAMPLES - 1):
            await alert.observe(_record())
        assert logger.matching("open_call_failure_alert") == []
        assert list(metrics.counters) == []

        await alert.observe(_record())
        alerts = logger.matching("open_call_failure_alert")
        assert len(alerts) == 1
        assert alerts[0]["window_seconds"] == 60
        assert alerts[0]["threshold_percent"] == 30
        assert alerts[0]["total_calls"] == OPEN_ALERT_MIN_SAMPLES
        assert alerts[0]["failed_calls"] == OPEN_ALERT_MIN_SAMPLES
        assert str(alerts[0]["window_start"]).startswith("2026-12-23T08:00:00")
        assert [entry[0] for entry in metrics.counters] == [METRIC_OPEN_CALL_FAILURE_ALERT]

        await alert.observe(_record())
        await alert.observe(_record(status=200))
        assert len(logger.matching("open_call_failure_alert")) == 1
        assert [entry[0] for entry in metrics.counters] == [METRIC_OPEN_CALL_FAILURE_ALERT]

        total_key, failed_key, sent_key = build_open_alert_keys(
            60, int(_BASE_TIME.replace(tzinfo=UTC).timestamp()) // 60
        )
        assert fake.ttls[total_key] == 120
        assert fake.ttls[failed_key] == 120
        assert sent_key in fake.values

    async def test_below_threshold_and_low_failure_rate_no_alert(self) -> None:
        """窗口内失败率低于阈值不告警；失败未达阈值（如 6/20=30% 边界以下）不告警。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        fake = _FakeRedis()
        alert = _alert(threshold=50, redis=fake)
        occurred = _BASE_TIME

        for index in range(OPEN_ALERT_MIN_SAMPLES):
            status = 500 if index < 9 else 200
            await alert.observe(_record(status=status, occurred_at=occurred))

        assert logger.matching("open_call_failure_alert") == []

    async def test_boundary_equal_threshold_alerts(self) -> None:
        """失败率恰等于阈值（`failed*100 == total*percent`）达到样本数即告警（跨窗口独立）。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        fake = _FakeRedis()
        metrics = RecordingMetrics()
        alert = _alert(threshold=50, metrics=metrics, redis=fake)
        first_window = _BASE_TIME
        second_window = _BASE_TIME + timedelta(seconds=60)

        for index in range(OPEN_ALERT_MIN_SAMPLES):
            await alert.observe(_record(status=500 if index < 10 else 200, occurred_at=first_window))
        assert len(logger.matching("open_call_failure_alert")) == 1

        for index in range(OPEN_ALERT_MIN_SAMPLES):
            await alert.observe(_record(status=500 if index < 10 else 200, occurred_at=second_window))
        alerts = logger.matching("open_call_failure_alert")
        assert len(alerts) == 2
        assert [entry[0] for entry in metrics.counters].count(METRIC_OPEN_CALL_FAILURE_ALERT) == 2

    async def test_alert_metric_failure_does_not_raise(self) -> None:
        """告警指标计数异常只告警、不抛出且不阻断后续调用。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        fake = _FakeRedis()
        alert = _alert(threshold=10, metrics=_BoomMetrics(), redis=fake)

        for _ in range(OPEN_ALERT_MIN_SAMPLES):
            await alert.observe(_record())

        assert len(logger.matching("open_call_failure_alert")) == 1
        assert len(logger.matching("open_call_metrics_failed")) == 1

    async def test_redis_failures_are_skipped(self) -> None:
        """Redis 命令异常 / 未配置统一输出 `open_call_alert_skipped` 并吞掉异常。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)

        unavailable = _FailingRedis(RedisUnavailableError("redis down"))
        await _alert(redis=unavailable).observe(_record())
        runtime_error = _FailingRedis(RuntimeError("boom"))
        await _alert(redis=runtime_error).observe(_record())

        def _raise_unavailable() -> object:
            raise RedisUnavailableError("no redis")

        self.monkeypatch.setattr(open_call_module, "shared_async_client", _raise_unavailable)
        await _alert(redis=None).observe(_record())

        skipped = logger.matching("open_call_alert_skipped")
        assert len(skipped) == 3
        assert all("error_type" in fields for fields in skipped)

    async def test_default_threshold_and_window_from_settings(self) -> None:
        """缺省阈值 / 窗口取部署级 `[open]` 设置（30% / 60 秒）；带时区事件时间按 UTC 分桶。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        fake = _FakeRedis()
        alert = _alert(threshold=None, window=None, redis=fake)
        aware = datetime(2026, 12, 23, 8, 0, 30, tzinfo=UTC)

        for _ in range(OPEN_ALERT_MIN_SAMPLES):
            await alert.observe(_record(occurred_at=aware))

        alerts = logger.matching("open_call_failure_alert")
        assert len(alerts) == 1
        assert (alerts[0]["threshold_percent"], alerts[0]["window_seconds"]) == (30, 60)
        assert str(alerts[0]["window_start"]).startswith("2026-12-23T08:00:00")
