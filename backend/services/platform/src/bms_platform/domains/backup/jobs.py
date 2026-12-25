"""备份域作业（05_02）：`platform.backup.run` 真实执行与 `platform.backup.cleanup` 清理。

- `BackupRunJob`：解析负载 `log_id`（可选 `task_id` / `trigger_source`）→ 构造执行服务（范围枚举 /
  执行器 / 对象存储 / 分布式锁 / 指标 / 部署级 `BackupConfig`）→ 执行并映射 `JobResult`；
- `BackupCleanupJob`：回收超时 `running` 记录并清理过期成功记录产物（回填 `disposed_at`），
  部分失败返回可重试失败；
- 两个 handler 均允许测试注入服务工厂；异常兜底只输出异常类名，不泄露摘要原文 / 凭据。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from bms_core.backup.base import BaseBackupExecutor
from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.core.logging import get_logger
from bms_core.core.plugin import resolve_plugin
from bms_core.db.session import DbSession
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.lock.base import BaseDistributedLock
from bms_core.metrics.base import BaseMetrics
from bms_core.storage.base import BaseObjectStorage
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.services.cleanup import BackupCleanupService
from bms_platform.domains.backup.services.execution import BackupExecutionService, BackupRunOutcome
from bms_platform.domains.backup.services.scope import BackupScopeBuilder

__all__ = ["BackupCleanupJob", "BackupRunJob"]

_LOGGER = get_logger("bms")

ExecutionServiceFactory = Callable[[DbSession, JobContext], BackupExecutionService]
"""执行服务工厂（测试注入替身）。"""

CleanupServiceFactory = Callable[[DbSession, JobContext], BackupCleanupService]
"""清理服务工厂（测试注入替身）。"""


def _optional_positive_int(value: object) -> int | None:
    """把负载值转为正整数（None / 非法 / 非正返回 None）。

    Args:
        value: 负载原值。

    Returns:
        int | None: 正整数或 None。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(str(value).strip())
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _resolve_executor(settings: Settings) -> BaseBackupExecutor:
    """按 `[backup_executor].provider` 解析备份执行器。

    Args:
        settings: 应用配置。

    Returns:
        BaseBackupExecutor: 备份执行器实例。
    """
    return cast(
        "BaseBackupExecutor",
        resolve_plugin(
            "backup_executor",
            settings.backup_executor.provider,
            expected_version=BaseBackupExecutor.contract_version,
        ),
    )


def _resolve_storage(settings: Settings) -> BaseObjectStorage:
    """按 `[storage].provider` 解析对象存储实现。

    Args:
        settings: 应用配置。

    Returns:
        BaseObjectStorage: 对象存储实例。
    """
    return cast(
        "BaseObjectStorage",
        resolve_plugin(
            "object_storage",
            settings.storage.provider,
            expected_version=BaseObjectStorage.contract_version,
        ),
    )


def _resolve_lock(settings: Settings) -> BaseDistributedLock:
    """按 `[distributed_lock].provider` 解析分布式锁实现。

    Args:
        settings: 应用配置。

    Returns:
        BaseDistributedLock: 分布式锁实例。
    """
    return cast(
        "BaseDistributedLock",
        resolve_plugin(
            "distributed_lock",
            settings.distributed_lock.provider,
            expected_version=BaseDistributedLock.contract_version,
        ),
    )


def _resolve_metrics(settings: Settings) -> BaseMetrics:
    """按 `[metrics].provider` 解析指标记录器。

    Args:
        settings: 应用配置。

    Returns:
        BaseMetrics: 指标记录器实例。
    """
    return cast(
        "BaseMetrics",
        resolve_plugin(
            "metrics",
            settings.metrics.provider,
            expected_version=BaseMetrics.contract_version,
        ),
    )


def _build_execution_service(settings: Settings, session: DbSession) -> BackupExecutionService:
    """构造备份执行服务（worker 侧按配置解析依赖；口令由执行器按需读取）。

    Args:
        settings: 应用配置。
        session: 平台库会话。

    Returns:
        BackupExecutionService: 执行服务。
    """
    storage = _resolve_storage(settings)
    return BackupExecutionService(
        BackupLogRepository(session),
        BackupTaskRepository(session),
        session,
        scope_builder=BackupScopeBuilder(settings, storage=storage),
        executor=_resolve_executor(settings),
        storage=storage,
        lock=_resolve_lock(settings),
        metrics=_resolve_metrics(settings),
        config=BackupConfig.from_settings(settings.backup),
    )


def _build_cleanup_service(settings: Settings, session: DbSession) -> BackupCleanupService:
    """构造备份清理服务。

    Args:
        settings: 应用配置。
        session: 平台库会话。

    Returns:
        BackupCleanupService: 清理服务。
    """
    return BackupCleanupService(
        BackupLogRepository(session),
        session,
        storage=_resolve_storage(settings),
        metrics=_resolve_metrics(settings),
        config=BackupConfig.from_settings(settings.backup),
    )


def _outcome_result(outcome: BackupRunOutcome) -> JobResult:
    """把执行结果映射为作业结果。

    Args:
        outcome: 备份执行结果。

    Returns:
        JobResult: 作业结果（成功 / 失败 + 可重试标记）。
    """
    output: ConcurrentStableDict[str, object] = ConcurrentStableDict(outcome.output)
    if outcome.status == "success":
        return JobResult.success(output, message=outcome.message)
    return JobResult.failed(outcome.message or "备份执行失败", retryable=outcome.retryable, output=output)


class BackupRunJob(BaseJobHandler):
    """备份执行作业（真实执行器：范围枚举 → 执行器 → 对象存储 → 记录 / 指标）。"""

    job_type = "platform.backup.run"
    description = "执行备份任务（任务 / 记录 / 幂等标识；真实执行器）"

    def __init__(self, *, service_factory: ExecutionServiceFactory | None = None) -> None:
        """初始化。

        Args:
            service_factory: 执行服务工厂（None 走真实依赖装配；测试可注入替身）。
        """
        self._service_factory = service_factory

    async def run(self, ctx: JobContext) -> JobResult:
        """执行备份作业。

        Args:
            ctx: 作业执行上下文（负载含 `log_id`，可选 `task_id` / `trigger_source`）。

        Returns:
            JobResult: 成功 / 失败（按记录状态与可重试性）。
        """
        settings = get_settings()
        ensure_job_plugins(settings)
        log_id = _optional_positive_int(ctx.payload.get("log_id"))
        if log_id is None:
            return JobResult.failed("备份作业负载缺少有效 log_id", retryable=False)
        task_id = _optional_positive_int(ctx.payload.get("task_id"))
        raw_source = ctx.payload.get("trigger_source")
        trigger_source = str(raw_source) if raw_source is not None else None
        try:
            async with ctx.session() as raw_session:
                session = cast("DbSession", raw_session)
                service = (
                    self._service_factory(session, ctx)
                    if self._service_factory is not None
                    else _build_execution_service(settings, session)
                )
                outcome = await service.run(
                    log_id,
                    task_id=task_id,
                    trigger_source=trigger_source,
                    attempt=ctx.attempt,
                    max_attempts=ctx.max_attempts,
                )
        except Exception as exc:
            _LOGGER.warning("backup_run_job_failed", job_id=ctx.job_id, error_type=type(exc).__name__)
            return JobResult.failed(
                f"备份执行异常：{type(exc).__name__}",
                retryable=True,
                output=ConcurrentStableDict({"log_id": log_id}),
            )
        return _outcome_result(outcome)


class BackupCleanupJob(BaseJobHandler):
    """备份清理作业：超时 `running` 回收 + 过期产物清理并回填 `disposed_at`。"""

    job_type = "platform.backup.cleanup"
    description = "回收超时备份记录并清理过期备份产物（回填 disposed_at 留痕）"

    def __init__(self, *, service_factory: CleanupServiceFactory | None = None) -> None:
        """初始化。

        Args:
            service_factory: 清理服务工厂（None 走真实依赖装配；测试可注入替身）。
        """
        self._service_factory = service_factory

    async def run(self, ctx: JobContext) -> JobResult:
        """执行备份清理作业。

        Args:
            ctx: 作业执行上下文（负载可选 `batch_limit`）。

        Returns:
            JobResult: 成功 / 部分失败可重试失败。
        """
        settings = get_settings()
        ensure_job_plugins(settings)
        batch_limit = _optional_positive_int(ctx.payload.get("batch_limit"))
        try:
            async with ctx.session() as raw_session:
                session = cast("DbSession", raw_session)
                service = (
                    self._service_factory(session, ctx)
                    if self._service_factory is not None
                    else _build_cleanup_service(settings, session)
                )
                outcome = await service.run(batch_limit=batch_limit)
        except Exception as exc:
            _LOGGER.warning("backup_cleanup_job_failed", job_id=ctx.job_id, error_type=type(exc).__name__)
            return JobResult.failed(f"备份清理异常：{type(exc).__name__}", retryable=True)
        output: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "reclaimed": outcome.reclaimed,
                "scanned": outcome.scanned,
                "disposed": outcome.disposed,
                "failed": outcome.failed,
                "batches": outcome.batches,
            }
        )
        if outcome.failed > 0:
            return JobResult.failed(outcome.message, retryable=True, output=output)
        return JobResult.success(output, message=outcome.message)
