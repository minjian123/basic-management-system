"""审计能力域：开放接口调用审计记录端口、事件实现、指标与失败率窗口告警（02_02 / 03_02）。

- `OpenCallAuditRecord`：开放接口调用审计记录（字段与 `sys_open_log` 表口径对齐；不承载密钥 / 令牌 /
  请求体敏感值）；
- `OpenCallAuditRecorder`：审计记录端口（`record` 异步）；默认实现 `LoggingOpenCallAuditRecorder` 以结构化
  日志事件 `open_call_audit` 输出（未装配场景兜底）；`EventOpenCallAuditRecorder` 为事件实现——写平台库
  发件箱（`open.call.logged`，由 platform `audit-chain` 有序组消费落 `sys_open_log`）、保留结构化日志、
  记录调用指标并评估失败率窗口告警；写发件箱失败降级为结构化日志 + 告警，不改变业务响应；
- `record_open_call_metrics`：开放调用量 / 失败 / 限流（81109）指标记录（指标器缺失为空操作）；
- `OpenCallFailureAlert`：全局固定窗口失败率告警（窗口内调用数 ≥ 20 且失败率 ≥ 阈值时每窗口告警一次；
  Redis 异常跳过告警不阻塞调用）；
- `sanitize_audit_error_msg`：错误摘要经既有日志脱敏（`mask_sensitive`）并截断 512 字符（不另起第二套脱敏）；
- `get_open_call_audit_recorder`：依赖注入提供者（应用状态可覆盖，默认无状态日志实现）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast

from fastapi import FastAPI, Request
from redis.asyncio import Redis as AsyncRedis

from bms_core.audit.emit import AuditEventEmitter
from bms_core.audit.events import OPEN_CALL_EVENT, build_open_call_event
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.core.logging import get_logger, mask_sensitive
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory
from bms_core.events.base import EventEnvelope
from bms_core.metrics.base import BaseMetrics
from bms_core.redis.base import shared_async_client

__all__ = [
    "AUDIT_ERROR_MSG_MAX_LENGTH",
    "METRIC_OPEN_CALL_FAILED",
    "METRIC_OPEN_CALL_FAILURE_ALERT",
    "METRIC_OPEN_CALL_TOTAL",
    "METRIC_OPEN_RATE_LIMITED",
    "OPEN_ALERT_MIN_SAMPLES",
    "EventOpenCallAuditRecorder",
    "LoggingOpenCallAuditRecorder",
    "OpenCallAuditRecord",
    "OpenCallAuditRecorder",
    "OpenCallEventEmitter",
    "OpenCallFailureAlert",
    "build_event_open_call_audit_recorder",
    "build_open_alert_keys",
    "get_open_call_audit_recorder",
    "record_open_call_metrics",
    "sanitize_audit_error_msg",
]

AUDIT_ERROR_MSG_MAX_LENGTH = 512
"""错误摘要最大长度（与 `sys_open_log.error_msg` 字段口径一致）。"""

METRIC_OPEN_CALL_TOTAL = "bms_open_call_total"
"""开放接口调用量计数（标签 `method` / `status`）。"""

METRIC_OPEN_CALL_FAILED = "bms_open_call_failed_total"
"""开放接口调用失败计数（`status >= 400`；标签 `method` / `status`）。"""

METRIC_OPEN_RATE_LIMITED = "bms_open_rate_limited_total"
"""开放接口限流拒绝计数（`error_code = 81109`；标签 `method`）。"""

METRIC_OPEN_CALL_FAILURE_ALERT = "bms_open_call_failure_alert_total"
"""开放接口失败率超阈值告警计数（无标签；每窗口至多一次）。"""

OPEN_ALERT_MIN_SAMPLES = 20
"""失败率告警最小样本数（窗口内调用数达到该值才评估，避免低流量误报）。"""

_LOGGER = get_logger("bms")


@dataclass(frozen=True)
class OpenCallAuditRecord(BaseValueObject):
    """开放接口调用审计记录（字段对齐 `sys_open_log`，不含敏感原值）。"""

    event_id: str
    """事件幂等键（调用方生成，如 `uuid4().hex`）。"""

    method: str
    """HTTP 方法。"""

    status: int
    """HTTP 状态码（成功 200；失败按异常 HTTP 状态）。"""

    occurred_at: datetime
    """事件发生时间（UTC naive）。"""

    tenant_id: str = ""
    """租户主键十进制字符串（未解析到租户为空串）。"""

    client_id: str = ""
    """调用方客户端业务标识（请求未提供为空串）。"""

    path: str = ""
    """请求路径（不含查询串）。"""

    ip: str = ""
    """来源 IP（解析失败为空串）。"""

    cost_time: int = 0
    """耗时（毫秒）。"""

    error_code: str = ""
    """业务错误码十进制字符串（成功为空串）。"""

    error_msg: str = ""
    """错误摘要（脱敏并截断 512 字符；成功为空串）。"""


def sanitize_audit_error_msg(message: str | None) -> str:
    """脱敏并截断错误摘要（复用既有脱敏实现，截断 512 字符）。

    Args:
        message: 原始错误摘要（可为 None / 空串）。

    Returns:
        str: 脱敏截断后的摘要；空入参为空串。
    """
    if not message:
        return ""
    masked = mask_sensitive(message)
    text = masked if isinstance(masked, str) else str(masked)
    return text.strip()[:AUDIT_ERROR_MSG_MAX_LENGTH]


def _log_open_call(record: OpenCallAuditRecord) -> None:
    """输出一条 `open_call_audit` 结构化日志（字段不含敏感原值）。

    Args:
        record: 开放调用审计记录。
    """
    _LOGGER.info(
        "open_call_audit",
        event_id=record.event_id,
        tenant_id=record.tenant_id,
        client_id=record.client_id,
        method=record.method,
        path=record.path,
        ip=record.ip,
        status=record.status,
        cost_time=record.cost_time,
        error_code=record.error_code,
        error_msg=record.error_msg,
        occurred_at=record.occurred_at.isoformat(),
    )


class OpenCallAuditRecorder(BaseFrameworkObject, ABC):
    """开放接口调用审计记录端口（默认日志实现；服务装配使用事件实现）。"""

    @abstractmethod
    async def record(self, record: OpenCallAuditRecord) -> None:
        """产出 / 记录一条开放调用审计记录。

        Args:
            record: 开放调用审计记录（不含密钥 / 令牌明文）。
        """


class LoggingOpenCallAuditRecorder(OpenCallAuditRecorder):
    """默认审计记录实现：以结构化日志事件 `open_call_audit` 输出（无状态、不落库；未装配兜底）。"""

    async def record(self, record: OpenCallAuditRecord) -> None:
        """写结构化日志事件（字段即记录字段，不含敏感原值）。

        Args:
            record: 开放调用审计记录。
        """
        _log_open_call(record)


class OpenCallEventEmitter(Protocol):
    """审计事件发射端口（`AuditEventEmitter.emit` 的结构契约，测试可注入替身）。"""

    async def emit(self, event: EventEnvelope, *, required: bool = False) -> bool:
        """把事件写入发件箱。

        Args:
            event: 事件信封。
            required: 是否强审计（写失败是否抛错）。

        Returns:
            bool: 写入成功 True。
        """
        ...


async def record_open_call_metrics(metrics: BaseMetrics | None, record: OpenCallAuditRecord) -> None:
    """记录开放调用指标（调用量 / 失败 / 限流；指标器缺失时为空操作）。

    Args:
        metrics: 指标器（可为 None）。
        record: 开放调用审计记录。
    """
    if metrics is None:
        return
    method = record.method.upper() or "unknown"
    labels: ConcurrentStableDict[str, str] = ConcurrentStableDict({"method": method, "status": str(record.status)})
    await metrics.counter(METRIC_OPEN_CALL_TOTAL, labels=labels)
    if record.status >= 400:
        await metrics.counter(METRIC_OPEN_CALL_FAILED, labels=labels)
    if record.error_code == str(int(ErrorCode.OPEN_RATE_LIMITED)):
        await metrics.counter(METRIC_OPEN_RATE_LIMITED, labels=ConcurrentStableDict({"method": method}))


def build_open_alert_keys(window_seconds: int, bucket: int) -> tuple[str, str, str]:
    """构造失败率告警窗口键（总数 / 失败数 / 已告警去重）。

    Args:
        window_seconds: 窗口长度（秒）。
        bucket: 窗口桶序号（`epoch 秒 // 窗口长度`）。

    Returns:
        tuple[str, str, str]: （总数键, 失败数键, 去重键）。
    """
    prefix = f"bms:open:alert:window:{window_seconds}:{bucket}"
    return f"{prefix}:total", f"{prefix}:failed", f"bms:open:alert:sent:{window_seconds}:{bucket}"


def _bucket_of(occurred_at: datetime, window_seconds: int) -> int:
    """计算事件时间所在窗口桶（naive 按 UTC 解释）。

    Args:
        occurred_at: 事件时间。
        window_seconds: 窗口长度（秒）。

    Returns:
        int: 窗口桶序号。
    """
    aware = occurred_at.replace(tzinfo=UTC) if occurred_at.tzinfo is None else occurred_at.astimezone(UTC)
    return int(aware.timestamp()) // window_seconds


class OpenCallFailureAlert(BaseFrameworkObject):
    """开放接口调用失败率窗口告警（全局固定窗口；同窗口只告警一次；异常跳过不阻塞调用）。"""

    def __init__(
        self,
        *,
        metrics: BaseMetrics | None = None,
        redis: AsyncRedis | None = None,
        threshold_percent: int | None = None,
        window_seconds: int | None = None,
    ) -> None:
        """初始化（阈值 / 窗口缺省取部署级 `[open]` 设置）。

        Args:
            metrics: 指标器（None 不记告警计数）。
            redis: 显式注入的异步客户端（None 取共享实例）。
            threshold_percent: 失败率阈值（百分比；None 取 `[open].alert_failure_rate_percent`）。
            window_seconds: 统计窗口（秒；None 取 `[open].alert_window_seconds`）。
        """
        open_settings = get_settings().open
        self._metrics = metrics
        self._redis = redis
        self._threshold_percent = (
            open_settings.alert_failure_rate_percent if threshold_percent is None else threshold_percent
        )
        self._window_seconds = open_settings.alert_window_seconds if window_seconds is None else window_seconds

    async def observe(self, record: OpenCallAuditRecord) -> None:
        """累计窗口计数并在超阈值时产出一次告警（任何异常不向上抛）。

        Args:
            record: 开放调用审计记录。
        """
        try:
            client = self._redis if self._redis is not None else shared_async_client()
            bucket = _bucket_of(record.occurred_at, self._window_seconds)
            total_key, failed_key, sent_key = build_open_alert_keys(self._window_seconds, bucket)
            ttl = max(60, self._window_seconds * 2)
            total = int(await client.incr(total_key))
            if total == 1:
                await client.expire(total_key, ttl)
            failed = 0
            if record.status >= 400:
                failed = int(await client.incr(failed_key))
                if failed == 1:
                    await client.expire(failed_key, ttl)
            else:
                raw = await client.get(failed_key)
                failed = int(raw) if raw is not None else 0
            if total < OPEN_ALERT_MIN_SAMPLES:
                return
            if failed * 100 < total * self._threshold_percent:
                return
            claimed = await client.set(sent_key, "1", nx=True, ex=ttl)
            if not claimed:
                return
            await self._emit_alert(bucket=bucket, total=total, failed=failed)
        except RedisUnavailableError as exc:
            _LOGGER.warning("open_call_alert_skipped", error_type=type(exc).__name__)
        except Exception as exc:
            _LOGGER.warning("open_call_alert_skipped", error_type=type(exc).__name__)

    async def _emit_alert(self, *, bucket: int, total: int, failed: int) -> None:
        """输出告警日志并记告警指标。

        Args:
            bucket: 窗口桶序号。
            total: 窗口内调用总数。
            failed: 窗口内失败调用数。
        """
        window_start = datetime.fromtimestamp(bucket * self._window_seconds, tz=UTC).isoformat()
        _LOGGER.warning(
            "open_call_failure_alert",
            window_seconds=self._window_seconds,
            window_start=window_start,
            total_calls=total,
            failed_calls=failed,
            threshold_percent=self._threshold_percent,
        )
        if self._metrics is None:
            return
        try:
            await self._metrics.counter(METRIC_OPEN_CALL_FAILURE_ALERT)
        except Exception as exc:
            _LOGGER.warning(
                "open_call_metrics_failed",
                metric=METRIC_OPEN_CALL_FAILURE_ALERT,
                error_type=type(exc).__name__,
            )


class EventOpenCallAuditRecorder(OpenCallAuditRecorder):
    """事件审计记录实现：写平台库发件箱 + 结构化日志 + 指标 + 失败率告警（异常不改变响应）。"""

    def __init__(
        self,
        *,
        emitter: OpenCallEventEmitter,
        metrics: BaseMetrics | None = None,
        alert: OpenCallFailureAlert | None = None,
    ) -> None:
        """初始化。

        Args:
            emitter: 审计事件发射器（缺省由装配工厂构造 `AuditEventEmitter`）。
            metrics: 指标器（None 不记指标）。
            alert: 失败率告警器（None 不做窗口告警）。
        """
        self._emitter = emitter
        self._metrics = metrics
        self._alert = alert

    async def record(self, record: OpenCallAuditRecord) -> None:
        """产出开放调用审计记录（指标 → 发件箱事件 → 结构化日志 → 失败率告警）。

        Args:
            record: 开放调用审计记录（不含密钥 / 令牌明文）。
        """
        await self._safe_metrics(record)
        emitted = await self._emit_event(record)
        _log_open_call(record)
        if not emitted:
            _LOGGER.warning("open_call_audit_degraded", event_id=record.event_id, event_type=OPEN_CALL_EVENT)
        if self._alert is not None:
            try:
                await self._alert.observe(record)
            except Exception as exc:
                _LOGGER.warning("open_call_alert_failed", event_id=record.event_id, error_type=type(exc).__name__)

    async def _safe_metrics(self, record: OpenCallAuditRecord) -> None:
        """记录调用指标（异常只告警，不影响审计与响应）。

        Args:
            record: 开放调用审计记录。
        """
        try:
            await record_open_call_metrics(self._metrics, record)
        except Exception as exc:
            _LOGGER.warning("open_call_metrics_failed", error_type=type(exc).__name__)

    async def _emit_event(self, record: OpenCallAuditRecord) -> bool:
        """写一条 `open.call.logged` 事件到平台库发件箱（失败返回 False）。

        Args:
            record: 开放调用审计记录。

        Returns:
            bool: 写入成功 True；失败 False（降级路径）。
        """
        event = build_open_call_event(
            event_id=record.event_id,
            tenant_id=record.tenant_id or None,
            client_id=record.client_id,
            method=record.method,
            path=record.path,
            ip=record.ip,
            status=record.status,
            cost_time=record.cost_time,
            error_code=record.error_code,
            error_msg=record.error_msg,
            occurred_at=record.occurred_at,
        )
        try:
            return bool(await self._emitter.emit(event, required=False))
        except Exception as exc:
            _LOGGER.warning("open_call_audit_emit_failed", event_id=record.event_id, error_type=type(exc).__name__)
            return False


def build_event_open_call_audit_recorder(app: FastAPI) -> EventOpenCallAuditRecorder:
    """按应用装配状态构造事件审计记录器（平台库发件箱 + 指标 + 失败率告警）。

    Args:
        app: 已装配服务应用（取 `settings` / `engine_registry` / `session_factory` / `metrics`）。

    Returns:
        EventOpenCallAuditRecorder: 事件审计记录器。
    """
    settings = cast("Settings", app.state.settings)
    recent = cast("BaseMetrics | None", getattr(app.state, "metrics", None))
    emitter = AuditEventEmitter(
        registry=cast("EngineRegistry", app.state.engine_registry),
        session_factory=cast("SessionFactory", app.state.session_factory),
        settings=settings,
        db_key=PLATFORM_DB_KEY,
        metrics=recent,
    )
    alert = OpenCallFailureAlert(metrics=recent)
    return EventOpenCallAuditRecorder(emitter=emitter, metrics=recent, alert=alert)


def get_open_call_audit_recorder(request: Request) -> OpenCallAuditRecorder:
    """取开放调用审计记录器（应用状态可覆盖，默认结构化日志实现）。

    Args:
        request: 请求对象。

    Returns:
        OpenCallAuditRecorder: 审计记录器实例。
    """
    assembled = getattr(request.app.state, "open_call_audit_recorder", None)
    if assembled is not None:
        return cast("OpenCallAuditRecorder", assembled)
    return LoggingOpenCallAuditRecorder()
