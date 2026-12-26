"""限流复核与降级指标告警及矩阵走查（Kiwi 3662）：RedisRateLimiter 降级 / 恢复 / 回落指标与脱敏日志。

为什么钉住：限流是唯一「Redis 不可用仍可降级」的能力域，降级后语义正确只解决业务可用性；
若没有低基数状态 / 转换 / 回落指标与脱敏日志，告警和排障无法判断是限流保护还是异常降级；
同时日志不得泄露限流键里的账号 / 手机号 / IP 或 Redis 异常原文，指标异常不得反过来阻断限流。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import fakeredis.aioredis
import pytest
import redis.exceptions

import bms_core.core.assembly as assembly_module
import bms_core.ratelimit.redis as redis_module
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.ratelimit.base import RateLimitRule
from bms_core.ratelimit.redis import (
    RATE_LIMIT_DEGRADED_GAUGE,
    RATE_LIMIT_DEPENDENCY,
    RATE_LIMIT_FALLBACK_COUNTER,
    RATE_LIMIT_TRANSITION_COUNTER,
    RedisRateLimiter,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3662)


class _BrokenAsyncRedis:
    """全部命令抛 `RedisError`（异常文本含敏感样本，验证日志脱敏）。"""

    async def incr(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down secret-token")

    async def expire(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down secret-token")

    async def ttl(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down secret-token")

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down secret-token")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down secret-token")

    async def aclose(self) -> None:
        """关闭成功。"""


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

    plugin_name = "recording_ratelimit"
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

    def gauge_entries(self, name: str) -> ConcurrentStableList[tuple[float, ConcurrentStableDict[str, str]]]:
        """取指定 gauge 的（值, 标签集）序列。"""
        rows: ConcurrentStableList[tuple[float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        for recorded, value, labels in self.gauges:
            if recorded == name and labels is not None:
                rows.add((value, ConcurrentStableDict(dict(labels))))
        return rows


class _BoomMetrics(BaseMetrics):
    """计数与 gauge 均抛异常的指标替身。"""

    plugin_name = "boom_ratelimit"
    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down secret-token")

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down secret-token")

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down secret-token")


class TestRedisRateLimitObservability(UnitCase):
    """降级 / 恢复 / 回落指标与脱敏日志。"""

    async def test_check_degrade_metrics_and_redacted_logs(self) -> None:
        """首次检查异常进入降级：三指标 + warning 脱敏日志；二次回落不重复转换 / 日志。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(redis_module, "_LOGGER", logger)
        metrics = PrometheusMetrics("platform")
        limiter = RedisRateLimiter(client=_BrokenAsyncRedis(), metrics=metrics)  # pyright: ignore[reportArgumentType]
        rule = RateLimitRule(limit=1, window=60)
        key = "bms:tenant-secret:rate:account:alice"

        first = await limiter.check(key, rule)
        second = await limiter.check(key, rule)

        assert (first.allowed, second.allowed) == (True, False)
        assert limiter.is_degraded is True
        degraded = logger.matching("ratelimit_redis_degraded")
        assert len(degraded) == 1
        level, fields = degraded[0]
        assert level == "warning"
        assert dict(cast("Any", fields)) == {
            "dependency": RATE_LIMIT_DEPENDENCY,
            "operation": "check",
            "error_type": "RedisError",
        }
        assert not logger.matching("ratelimit_redis_recovered")
        text = logger.all_text()
        assert "tenant-secret" not in text
        assert "alice" not in text
        assert "redis down" not in text
        assert "secret-token" not in text

        body, _content_type = metrics.render() or (b"", "")
        rendered = body.decode("utf-8")
        assert f"HELP {RATE_LIMIT_DEGRADED_GAUGE} {METRIC_DOCS[RATE_LIMIT_DEGRADED_GAUGE]}" in rendered
        assert f"HELP {RATE_LIMIT_TRANSITION_COUNTER} {METRIC_DOCS[RATE_LIMIT_TRANSITION_COUNTER]}" in rendered
        assert f"HELP {RATE_LIMIT_FALLBACK_COUNTER} {METRIC_DOCS[RATE_LIMIT_FALLBACK_COUNTER]}" in rendered
        assert 'bms_rate_limit_degraded{dependency="redis",service="platform"} 1.0' in rendered
        assert 'bms_rate_limit_transition_total{dependency="redis",service="platform",to="degraded"} 1.0' in rendered
        assert 'bms_rate_limit_fallback_total{dependency="redis",operation="check",service="platform"} 2.0' in rendered

    async def test_reset_and_peek_state_and_recovery(self) -> None:
        """reset / peek 同样维护降级与恢复；恢复后正常操作不重复转换。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(redis_module, "_LOGGER", logger)
        recording = _RecordingMetrics()
        broken = _BrokenAsyncRedis()
        limiter = RedisRateLimiter(client=broken, metrics=recording)  # pyright: ignore[reportArgumentType]
        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)

        await limiter.reset("bms:t1:rate:user:1")
        await limiter.peek("bms:t1:rate:user:1")
        assert limiter.is_degraded is True
        degraded = logger.matching("ratelimit_redis_degraded")
        assert len(degraded) == 1
        degraded_fields = cast("Any", degraded[0][1])
        assert dict(degraded_fields) == {
            "dependency": RATE_LIMIT_DEPENDENCY,
            "operation": "reset",
            "error_type": "RedisError",
        }
        fallback_rows = recording.counter_labels(RATE_LIMIT_FALLBACK_COUNTER)
        assert [dict(row) for row in fallback_rows] == [
            {"dependency": "redis", "operation": "reset"},
            {"dependency": "redis", "operation": "peek"},
        ]

        limiter._client = fake
        await fake.set("bms:t1:rate:user:1", "2")
        assert await limiter.peek("bms:t1:rate:user:1") == 2
        assert limiter.is_degraded is False
        recovered = logger.matching("ratelimit_redis_recovered")
        assert len(recovered) == 1
        assert recovered[0][0] == "info"
        assert dict(cast("Any", recovered[0][1])) == {
            "dependency": RATE_LIMIT_DEPENDENCY,
            "operation": "peek",
        }

        limiter._client = broken
        await limiter.reset("bms:t1:rate:user:1")
        limiter._client = fake
        await limiter.reset("bms:t1:rate:user:1")
        await limiter.reset("bms:t1:rate:user:1")
        assert limiter.is_degraded is False
        assert len(logger.matching("ratelimit_redis_degraded")) == 2
        assert len(logger.matching("ratelimit_redis_recovered")) == 2

        transitions = recording.counter_labels(RATE_LIMIT_TRANSITION_COUNTER)
        assert [row.get("to") for row in transitions] == ["degraded", "recovered", "degraded", "recovered"]
        gauges = recording.gauge_entries(RATE_LIMIT_DEGRADED_GAUGE)
        assert [(value, dict(labels)) for value, labels in gauges] == [
            (1.0, {"dependency": "redis"}),
            (0.0, {"dependency": "redis"}),
            (1.0, {"dependency": "redis"}),
            (0.0, {"dependency": "redis"}),
        ]
        assert all("key" not in row and "target" not in row for row in transitions)
        await fake.aclose()

    async def test_metrics_none_and_recording_labels(self) -> None:
        """metrics=None 跳过指标；注入记录型指标时标签仅 dependency / operation / to。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(redis_module, "_LOGGER", logger)
        plain = RedisRateLimiter(client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]
        assert plain.metrics is None
        decision = await plain.check("k", RateLimitRule(limit=2))
        assert (decision.allowed, decision.limit, decision.remaining) == (True, 2, 1)
        assert 0 < decision.reset_after <= 60
        assert not logger.matching("ratelimit_metric_error")

        recording = _RecordingMetrics()
        limiter = RedisRateLimiter(client=_BrokenAsyncRedis(), metrics=recording)  # pyright: ignore[reportArgumentType]
        await limiter.check("bms:t1:rate:account:bob", RateLimitRule(limit=1))

        assert [dict(row) for row in recording.counter_labels(RATE_LIMIT_TRANSITION_COUNTER)] == [
            {"dependency": "redis", "to": "degraded"}
        ]
        assert [dict(row) for row in recording.counter_labels(RATE_LIMIT_FALLBACK_COUNTER)] == [
            {"dependency": "redis", "operation": "check"}
        ]
        gauges = recording.gauge_entries(RATE_LIMIT_DEGRADED_GAUGE)
        assert [(value, dict(labels)) for value, labels in gauges] == [(1.0, {"dependency": "redis"})]
        text = logger.all_text()
        assert "bob" not in text and "bms:t1" not in text

    async def test_failing_metrics_do_not_block_and_redact(self) -> None:
        """指标抛错吞掉并 warning `ratelimit_metric_error`，不阻断限流、不泄露异常原文。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(redis_module, "_LOGGER", logger)
        broken = _BrokenAsyncRedis()
        limiter = RedisRateLimiter(client=broken, metrics=_BoomMetrics())  # pyright: ignore[reportArgumentType]

        decision = await limiter.check("bms:t1:rate:ip:10.0.0.1", RateLimitRule(limit=1))
        assert decision.allowed is True
        assert limiter.is_degraded is True
        errors = logger.matching("ratelimit_metric_error")
        assert len(errors) == 3
        for level, fields in errors:
            assert level == "warning"
            assert dict(cast("Any", fields)) == {
                "dependency": "redis",
                "operation": "check",
                "error_type": "RuntimeError",
            }
        assert "metrics down" not in logger.all_text()
        assert "10.0.0.1" not in logger.all_text()

        fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
        limiter._client = fake
        recovered = await limiter.check("bms:t1:rate:ip:10.0.0.1", RateLimitRule(limit=2))
        assert recovered.allowed is True
        assert limiter.is_degraded is False
        assert len(logger.matching("ratelimit_redis_recovered")) == 1
        assert len(logger.matching("ratelimit_metric_error")) == 5
        await fake.aclose()

    async def test_factory_resolves_metrics_and_defaults_none(self) -> None:
        """工厂解析 `[metrics].provider` 注入；直接构造缺省 metrics=None 兼容。"""
        recording = _RecordingMetrics()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return recording

        self.monkeypatch.setattr(assembly_module, "resolve_plugin", _resolve)
        settings = Settings()
        limiter = assembly_module.RedisRateLimiterFactory(settings).create()

        assert isinstance(limiter, RedisRateLimiter)
        assert limiter.metrics is recording
        assert recorded[0][0] == "metrics"
        assert recorded[0][1] == settings.metrics.provider
        assert recorded[0][2] == BaseMetrics.contract_version
        assert RedisRateLimiter(client=_BrokenAsyncRedis()).metrics is None  # pyright: ignore[reportArgumentType]
