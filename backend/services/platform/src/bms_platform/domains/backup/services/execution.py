"""备份真实执行服务（05_02：`platform.backup.run` 执行体核心逻辑）。

- 记录状态机：记录不存在 / 非 `running` 幂等跳过；可重试失败仅写脱敏 `error_msg` 保持 `running`
  （避免重试间隙被 05_01 触发 / 派发判定无执行中）；最后一次尝试或不可重试异常收敛 `failed`
  并写 `finished_at` / `cost_time`；成功写 `file_key` / `size` / `cost_time` / `started_at` /
  `finished_at` / `retention_until`；
- 并发保护：同任务执行锁 `bms:global:lock:backup:run:{task_id}`（TTL=`run_timeout_seconds`、`wait=0`；
  锁被占 / Redis 不可用 fail-closed 返回可重试失败且不改记录），叠加 `running` 记录与作业中心租约；
- 产物：执行器返回 `tar.gz` → 统一对象存储 `put`（key=`bms:global:backups:{task_id}/{log_id}.tar.gz`）；
- 指标与告警：4 个备份指标（低基数标签）；`failure_alert_enabled` 控制 `backup_run_failed` 日志级别。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from bms_core.backup.base import (
    BackupInvalidTargetError,
    BackupRequest,
    BaseBackupExecutor,
    build_backup_object_key,
    is_retryable_backup_error,
    sanitize_error_summary,
)
from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.metrics.base import BaseMetrics
from bms_core.models.platform.backup import BACKUP_LOG_STATUS_RUNNING
from bms_core.storage.base import BaseObjectStorage, StoredObject
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.services.scope import BackupScopeBuilder

__all__ = [
    "BACKUP_RUN_METRIC_DURATION",
    "BACKUP_RUN_METRIC_LAST_SUCCESS",
    "BACKUP_RUN_METRIC_TOTAL",
    "BackupExecutionService",
    "BackupRunOutcome",
    "backup_run_lock_key",
]

_LOGGER = get_logger("bms")

BACKUP_RUN_METRIC_TOTAL = "bms_backup_run_total"
"""备份执行计数（counter；labels `target` / `result`）。"""

BACKUP_RUN_METRIC_DURATION = "bms_backup_run_duration_seconds"
"""备份执行耗时直方图（histogram；labels `target` / `result`）。"""

BACKUP_RUN_METRIC_LAST_SUCCESS = "bms_backup_last_success_timestamp_seconds"
"""最近一次成功完成时刻（gauge；labels `target`；Unix 秒）。"""

BACKUP_RUN_LOCK_RESOURCE_PREFIX = "backup:run:"
"""同任务执行锁资源名前缀（`build_lock_key(tenant=None, resource=...)`）。"""


def backup_run_lock_key(task_id: int) -> str:
    """构造同任务执行期分布式锁键。

    Args:
        task_id: 备份任务主键。

    Returns:
        str: 锁键（`bms:global:lock:backup:run:{task_id}`）。
    """
    return build_lock_key(tenant=None, resource=f"{BACKUP_RUN_LOCK_RESOURCE_PREFIX}{task_id}")


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，与表列同形）。

    Returns:
        datetime: 当前时刻。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _cost_ms(later: datetime, earlier: datetime) -> int:
    """计算毫秒耗时（非负）。

    Args:
        later: 结束时刻。
        earlier: 开始时刻。

    Returns:
        int: 耗时（毫秒）。
    """
    return max(0, int((later - earlier).total_seconds() * 1000))


@dataclass(frozen=True)
class BackupRunOutcome(BaseValueObject):
    """备份执行结果（`BackupRunJob` 据此映射 `JobResult`）。"""

    status: str
    """结果状态（`success` / `failed`）。"""

    message: str = ""
    """给运营看的一句话说明。"""

    retryable: bool = False
    """失败是否可交作业中心重试。"""

    output: ConcurrentStableFrozenDict[str, object] = field(
        default_factory=lambda: ConcurrentStableFrozenDict[str, object]()
    )
    """非敏感输出摘要。"""


def _outcome(
    status: str,
    message: str,
    *,
    retryable: bool = False,
    fields: ConcurrentStableDict[str, object] | None = None,
) -> BackupRunOutcome:
    """构造执行结果。

    Args:
        status: 结果状态。
        message: 说明。
        retryable: 是否可重试。
        fields: 输出字段（非敏感）。

    Returns:
        BackupRunOutcome: 执行结果。
    """
    base_fields: ConcurrentStableDict[str, object] = (
        fields if fields is not None else ConcurrentStableDict[str, object]()
    )
    output: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(base_fields)
    return BackupRunOutcome(status=status, message=message, retryable=retryable, output=output)


class BackupExecutionService(BaseFrameworkObject):
    """备份执行服务（由 `platform.backup.run` handler 调用；依赖可注入便于单测）。"""

    def __init__(
        self,
        log_repo: BackupLogRepository,
        task_repo: BackupTaskRepository,
        session: DbSession,
        *,
        scope_builder: BackupScopeBuilder,
        executor: BaseBackupExecutor,
        storage: BaseObjectStorage,
        lock: BaseDistributedLock,
        metrics: BaseMetrics,
        config: BackupConfig,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """初始化。

        Args:
            log_repo: 执行记录仓储。
            task_repo: 任务仓储。
            session: 平台库会话。
            scope_builder: 备份范围枚举器。
            executor: 当前配置解析出的备份执行器。
            storage: 统一对象存储实现。
            lock: 分布式锁实现（同任务执行期互斥）。
            metrics: 指标记录器。
            config: 生效参数（取 `run_timeout_seconds` / `failure_alert_enabled`）。
            clock: 时钟（测试注入；缺省当前 UTC naive）。
        """
        self._logs = log_repo
        self._tasks = task_repo
        self._session = session
        self._scope_builder = scope_builder
        self._executor = executor
        self._storage = storage
        self._lock = lock
        self._metrics = metrics
        self._config = config
        self._clock = clock if clock is not None else _utc_now

    async def run(
        self,
        log_id: int,
        *,
        task_id: int | None = None,
        trigger_source: str | None = None,
        attempt: int = 1,
        max_attempts: int = 1,
    ) -> BackupRunOutcome:
        """执行一次备份（幂等、加锁、写记录与指标日志）。

        Args:
            log_id: 执行记录主键。
            task_id: 负载携带的任务主键（可选；不一致视为非法负载）。
            trigger_source: 负载携带的触发来源（可选；不参与校验，记录快照为准）。
            attempt: 本次尝试序号（自 1 起）。
            max_attempts: 最大尝试次数。

        Returns:
            BackupRunOutcome: 执行结果。
        """
        del trigger_source
        async with self._session.begin():
            log = await self._logs.get(log_id)
            if log is None:
                return _outcome(
                    "failed",
                    "备份记录不存在",
                    fields=ConcurrentStableDict({"log_id": log_id}),
                )
            if task_id is not None and int(log.task_id) != int(task_id):
                return _outcome(
                    "failed",
                    "备份记录与负载任务不一致",
                    fields=ConcurrentStableDict({"log_id": log_id}),
                )
            if log.status != BACKUP_LOG_STATUS_RUNNING:
                _LOGGER.info("backup_run_skipped", log_id=log_id, status=log.status)
                return _outcome(
                    "success",
                    f"记录已是终态（{log.status}），幂等跳过",
                    fields=ConcurrentStableDict({"log_id": log_id, "skipped": True}),
                )
            resolved_task_id = int(log.task_id)
            target_snapshot = log.target
            source_snapshot = log.trigger_source
        lock_key = backup_run_lock_key(resolved_task_id)
        try:
            token = await self._lock.acquire(lock_key, ttl=self._config.run_timeout_seconds, wait=0.0)
        except Exception as exc:
            _LOGGER.warning(
                "backup_run_lock_unavailable",
                log_id=log_id,
                task_id=resolved_task_id,
                error_type=type(exc).__name__,
            )
            return _outcome(
                "failed",
                "备份执行锁不可用",
                retryable=True,
                fields=ConcurrentStableDict({"log_id": log_id, "task_id": resolved_task_id}),
            )
        if token is None:
            _LOGGER.warning("backup_run_lock_busy", log_id=log_id, task_id=resolved_task_id)
            return _outcome(
                "failed",
                "同任务备份执行锁被占用",
                retryable=True,
                fields=ConcurrentStableDict({"log_id": log_id, "task_id": resolved_task_id}),
            )
        try:
            return await self._execute_locked(
                log_id=log_id,
                task_id=resolved_task_id,
                target=target_snapshot,
                trigger_source=source_snapshot,
                attempt=max(1, attempt),
                max_attempts=max(1, max_attempts),
            )
        finally:
            try:
                await self._lock.release(lock_key, token)
            except Exception as exc:
                _LOGGER.warning(
                    "backup_run_lock_release_failed",
                    log_id=log_id,
                    task_id=resolved_task_id,
                    error_type=type(exc).__name__,
                )

    async def _execute_locked(
        self,
        *,
        log_id: int,
        task_id: int,
        target: str,
        trigger_source: str,
        attempt: int,
        max_attempts: int,
    ) -> BackupRunOutcome:
        """持有执行锁后的实际执行（开始标记 → 范围组装 → 执行器 → 上传 → 成功收敛）。

        Args:
            log_id: 执行记录主键。
            task_id: 任务主键。
            target: 执行时目标快照。
            trigger_source: 触发来源快照。
            attempt: 本次尝试序号。
            max_attempts: 最大尝试次数。

        Returns:
            BackupRunOutcome: 执行结果。
        """
        now = self._clock()
        async with self._session.begin():
            log = await self._logs.get(log_id)
            if log is None:
                return _outcome("failed", "备份记录不存在", fields=ConcurrentStableDict({"log_id": log_id}))
            if log.status != BACKUP_LOG_STATUS_RUNNING:
                return _outcome(
                    "success",
                    f"记录已是终态（{log.status}），幂等跳过",
                    fields=ConcurrentStableDict({"log_id": log_id, "skipped": True}),
                )
            task = await self._tasks.get(task_id)
            started_at = log.started_at if log.started_at is not None else now
            retention_days = int(task.retention_days) if task is not None else 0
            if task is not None:
                await self._logs.mark_started(log_id, now=now)
        if task is None:
            return await self._finish_failure(
                log_id=log_id,
                task_id=task_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                started_at=started_at,
                exc=BackupInvalidTargetError("备份任务不存在"),
                error_type="BackupTaskNotFound",
            )
        try:
            request = await self._build_request(
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                now=now,
            )
            artifact = await self._executor.backup(request)
            object_key = build_backup_object_key(task_id, log_id)
            stored = await self._storage.put(object_key, artifact.payload, content_type=artifact.content_type)
        except Exception as exc:
            return await self._finish_failure(
                log_id=log_id,
                task_id=task_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                started_at=started_at,
                exc=exc,
                error_type=type(exc).__name__,
            )
        finished_at = self._clock()
        cost_time = _cost_ms(finished_at, started_at)
        retention_until = finished_at + timedelta(days=retention_days)
        try:
            async with self._session.begin():
                updated = await self._logs.mark_success(
                    log_id,
                    file_key=object_key,
                    size=stored.size,
                    cost_time=cost_time,
                    started_at=started_at,
                    finished_at=finished_at,
                    retention_until=retention_until,
                    now=finished_at,
                )
        except Exception as exc:
            await self._safe_delete(object_key)
            return await self._finish_failure(
                log_id=log_id,
                task_id=task_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                started_at=started_at,
                exc=exc,
                error_type=type(exc).__name__,
            )
        if not updated:
            await self._safe_delete(object_key)
            await self._record_failure(
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                started_at=started_at,
                finished_at=finished_at,
                error_type="RecordStateChanged",
            )
            return _outcome(
                "failed",
                "备份记录状态已变更，已回滚产物",
                retryable=False,
                fields=ConcurrentStableDict({"log_id": log_id, "task_id": task_id}),
            )
        await self._record_success(
            task_id=task_id,
            log_id=log_id,
            target=target,
            trigger_source=trigger_source,
            attempt=attempt,
            stored=stored,
            cost_time=cost_time,
            finished_at=finished_at,
        )
        return _outcome(
            "success",
            "备份执行成功",
            fields=ConcurrentStableDict(
                {
                    "log_id": log_id,
                    "task_id": task_id,
                    "file_key": object_key,
                    "size": stored.size,
                    "cost_time": cost_time,
                }
            ),
        )

    async def _build_request(
        self,
        *,
        task_id: int,
        log_id: int,
        target: str,
        trigger_source: str,
        now: datetime,
    ) -> BackupRequest:
        """按范围组装备份请求（`target=db` / `minio` 由范围枚举器决定）。

        Args:
            task_id: 任务主键。
            log_id: 记录主键。
            target: 目标快照。
            trigger_source: 触发来源。
            now: 当前时刻。

        Returns:
            BackupRequest: 备份请求。
        """
        return await self._scope_builder.build_request(
            task_id=task_id,
            log_id=log_id,
            target=target,
            trigger_source=trigger_source,
            engine=self._executor.plugin_name,
            now=now,
        )

    async def _finish_failure(
        self,
        *,
        log_id: int,
        task_id: int,
        target: str,
        trigger_source: str,
        attempt: int,
        max_attempts: int,
        started_at: datetime,
        exc: BaseException,
        error_type: str,
    ) -> BackupRunOutcome:
        """收敛失败：按可重试性写记录 / 指标 / 告警日志并返回结果。

        Args:
            log_id: 执行记录主键。
            task_id: 任务主键。
            target: 目标快照。
            trigger_source: 触发来源。
            attempt: 本次尝试序号。
            max_attempts: 最大尝试次数。
            started_at: 实际开始时间。
            exc: 捕获的异常。
            error_type: 日志用异常类型名。

        Returns:
            BackupRunOutcome: 失败结果。
        """
        now = self._clock()
        retryable_error = is_retryable_backup_error(exc)
        terminal = (not retryable_error) or attempt >= max_attempts
        message = sanitize_error_summary(f"{error_type}: {exc}")
        try:
            async with self._session.begin():
                if terminal:
                    await self._logs.mark_failed(
                        log_id,
                        message=message,
                        cost_time=_cost_ms(now, started_at),
                        finished_at=now,
                        now=now,
                    )
                else:
                    await self._logs.mark_retry_failed(log_id, message=message, now=now)
        except Exception as db_exc:
            _LOGGER.warning(
                "backup_run_record_failure_failed",
                log_id=log_id,
                task_id=task_id,
                error_type=type(db_exc).__name__,
            )
        await self._record_failure(
            task_id=task_id,
            log_id=log_id,
            target=target,
            trigger_source=trigger_source,
            attempt=attempt,
            max_attempts=max_attempts,
            started_at=started_at,
            finished_at=now,
            error_type=error_type,
        )
        return _outcome(
            "failed",
            message,
            retryable=retryable_error,
            fields=ConcurrentStableDict(
                {"log_id": log_id, "task_id": task_id, "attempt": attempt, "retryable": retryable_error}
            ),
        )

    async def _record_success(
        self,
        *,
        task_id: int,
        log_id: int,
        target: str,
        trigger_source: str,
        attempt: int,
        stored: StoredObject,
        cost_time: int,
        finished_at: datetime,
    ) -> None:
        """记录成功指标与结构化日志（指标失败只告警，不影响业务结果）。

        Args:
            task_id: 任务主键。
            log_id: 执行记录主键。
            target: 目标快照。
            trigger_source: 触发来源。
            attempt: 本次尝试序号。
            stored: 对象存储写入结果。
            cost_time: 耗时（毫秒）。
            finished_at: 完成时间（UTC naive）。
        """
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict({"target": target, "result": "success"})
        try:
            await self._metrics.counter(BACKUP_RUN_METRIC_TOTAL, value=1.0, labels=labels)
            await self._metrics.histogram(BACKUP_RUN_METRIC_DURATION, value=cost_time / 1000.0, labels=labels)
            await self._metrics.gauge(
                BACKUP_RUN_METRIC_LAST_SUCCESS,
                value=finished_at.replace(tzinfo=UTC).timestamp(),
                labels=ConcurrentStableDict({"target": target}),
            )
        except Exception as exc:
            _LOGGER.warning("backup_run_metrics_failed", log_id=log_id, error_type=type(exc).__name__)
        _LOGGER.info(
            "backup_run_finished",
            task_id=task_id,
            log_id=log_id,
            target=target,
            trigger_source=trigger_source,
            size=stored.size,
            cost_time=cost_time,
            attempt=attempt,
        )

    async def _record_failure(
        self,
        *,
        task_id: int,
        log_id: int,
        target: str,
        trigger_source: str,
        attempt: int,
        max_attempts: int,
        started_at: datetime,
        finished_at: datetime,
        error_type: str,
    ) -> None:
        """记录失败指标与结构化告警日志（不泄露错误原文 / 凭据 / 路径）。

        Args:
            task_id: 任务主键。
            log_id: 执行记录主键。
            target: 目标快照。
            trigger_source: 触发来源。
            attempt: 本次尝试序号。
            max_attempts: 最大尝试次数。
            started_at: 实际开始时间。
            finished_at: 本次失败时刻。
            error_type: 异常类型名。
        """
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict({"target": target, "result": "failed"})
        try:
            await self._metrics.counter(BACKUP_RUN_METRIC_TOTAL, value=1.0, labels=labels)
            await self._metrics.histogram(
                BACKUP_RUN_METRIC_DURATION,
                value=_cost_ms(finished_at, started_at) / 1000.0,
                labels=labels,
            )
        except Exception as exc:
            _LOGGER.warning("backup_run_metrics_failed", log_id=log_id, error_type=type(exc).__name__)
        if self._config.failure_alert_enabled:
            _LOGGER.error(
                "backup_run_failed",
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                error_type=error_type,
            )
        else:
            _LOGGER.warning(
                "backup_run_failed",
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                attempt=attempt,
                max_attempts=max_attempts,
                error_type=error_type,
                alert=False,
            )

    async def _safe_delete(self, object_key: str) -> None:
        """尽力删除已上传对象（失败只告警，不掩盖原始失败）。

        Args:
            object_key: 对象 key。
        """
        try:
            await self._storage.delete(object_key)
        except Exception as exc:
            _LOGGER.warning(
                "backup_run_object_cleanup_failed",
                error_type=type(exc).__name__,
            )
