"""备份任务调度派发服务（05_01）：到期扫描 / 条件 UPDATE 抢占 / 写记录 / 提交作业。

- 由 05_03 每日备份内置任务经既有 `sys_task` 调度链路调用内部端点 `POST /api/v1/platform/internal/backups/dispatch`；
- `sys_backup_task` 为备份周期唯一事实源（不逐任务镜像 `sys_task`），到期只产 `platform.backup.run` 作业；
- 同任务与手动触发共用短分布式锁键（`backup:task:{task_id}`）；已有执行中 / 锁被占时写 `skipped` 记录并推进排期；
- 单任务失败不拖垮整批（事务回滚该任务抢占与记录，计入 `failures`），锁失败只计入 `failed` 并告警。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from sqlalchemy.exc import IntegrityError

from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.lock.base import BaseDistributedLock
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SKIPPED,
    BACKUP_TARGET_DB,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_core.tasks.cron import next_fire, parse_cron
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import (
    BackupDispatchFailure,
    BackupDispatchResult,
)
from bms_platform.domains.backup.services.task import BACKUP_RUN_JOB_TYPE, BACKUP_TASK_LOCK_TTL, backup_task_lock_key

__all__ = [
    "BACKUP_DISPATCH_BATCH_SIZE",
    "DEFAULT_BACKUP_TASK_CRON",
    "DEFAULT_BACKUP_TASK_NAME",
    "DEFAULT_BACKUP_TASK_REMARK",
    "BackupDispatchService",
]

_LOGGER = get_logger("bms")

BACKUP_DISPATCH_BATCH_SIZE = 100
"""单轮派发候选上限。"""

DEFAULT_BACKUP_TASK_NAME = "每日全量备份"
"""无启用任务时兜底创建的默认备份任务名称（唯一性判重键）。"""

DEFAULT_BACKUP_TASK_CRON = "0 2 * * *"
"""默认备份任务调度表达式（UTC 每日 02:00）。"""

DEFAULT_BACKUP_TASK_REMARK = "系统默认每日全量备份（无启用备份任务时兜底）"
"""默认备份任务备注。"""

_SKIPPED_RUNNING_MESSAGE = "同任务执行中"


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，与表列同形）。

    Returns:
        datetime: 当前时刻。
    """
    return datetime.now(UTC).replace(tzinfo=None)


class BackupDispatchService(BaseFrameworkObject):
    """备份任务调度派发服务（平台库；事务逐任务开启）。"""

    def __init__(
        self,
        task_repo: BackupTaskRepository,
        log_repo: BackupLogRepository,
        uow: UnitOfWork,
        *,
        runner: JobRunner,
        lock: BaseDistributedLock,
        clock: Callable[[], datetime] | None = None,
        batch_size: int = BACKUP_DISPATCH_BATCH_SIZE,
    ) -> None:
        """初始化。

        Args:
            task_repo: 任务仓储。
            log_repo: 执行记录仓储。
            uow: 平台库工作单元。
            runner: 作业提交器。
            lock: 分布式锁（与手动触发共用同任务锁键）。
            clock: 时钟（测试注入；缺省当前 UTC naive）。
            batch_size: 单轮候选上限。
        """
        self._tasks = task_repo
        self._logs = log_repo
        self._uow = uow
        self._runner = runner
        self._lock = lock
        self._clock = clock if clock is not None else _utc_now
        self._batch_size = batch_size

    async def dispatch(self, *, ensure_default: bool = False) -> BackupDispatchResult:
        """扫描并派发全部到期备份任务。

        Args:
            ensure_default: 无启用任务时是否兜底创建 / 重新启用默认每日全量备份任务
                （内部派发端点传 True；服务默认 False 保持 05_01 纯派发语义）。

        Returns:
            BackupDispatchResult: 扫描 / 派发 / 跳过 / 失败计数与失败明细。
        """
        now = self._clock()
        if ensure_default:
            await self._ensure_default_task(now)
        async with self._uow.begin():
            candidates = await self._tasks.list_due(now=now, limit=self._batch_size)
            task_ids = ConcurrentStableList(int(item.id) for item in candidates)
        dispatched = 0
        skipped = 0
        failed = 0
        failures: ConcurrentStableList[BackupDispatchFailure] = ConcurrentStableList()
        for task_id in task_ids:
            outcome, error = await self._dispatch_one(task_id, now)
            if outcome == "dispatched":
                dispatched += 1
            elif outcome == "skipped":
                skipped += 1
            else:
                failed += 1
                failures.add(BackupDispatchFailure(task_id=task_id, error=error or "UnknownError"))
        _LOGGER.info(
            "backup_tasks_dispatched",
            scanned=len(task_ids),
            dispatched=dispatched,
            skipped=skipped,
            failed=failed,
        )
        return BackupDispatchResult(
            scanned=len(task_ids),
            dispatched=dispatched,
            skipped=skipped,
            failed=failed,
            failures=failures,
        )

    async def _ensure_default_task(self, now: datetime) -> None:
        """无启用任务时幂等创建 / 重新启用默认每日全量备份任务并置为到期。

        Args:
            now: 当前时刻（UTC naive）。
        """
        try:
            async with self._uow.begin():
                if await self._tasks.has_enabled():
                    return
                existing = await self._tasks.get_by_name(DEFAULT_BACKUP_TASK_NAME)
                if existing is not None:
                    enabled = await self._tasks.enable_due(int(existing.id), now=now)
                    _LOGGER.warning("backup_default_task_enabled", task_id=int(existing.id), changed=enabled)
                    return
                config = await BackupConfig.load(None)
                created = await self._tasks.add(
                    SysBackupTask(
                        name=DEFAULT_BACKUP_TASK_NAME,
                        cron=DEFAULT_BACKUP_TASK_CRON,
                        target=BACKUP_TARGET_DB,
                        retention_days=config.default_retention_days,
                        status=BACKUP_TASK_STATUS_ENABLED,
                        next_run_at=now,
                        last_run_at=None,
                        remark=DEFAULT_BACKUP_TASK_REMARK,
                    )
                )
                _LOGGER.warning("backup_default_task_created", task_id=int(created.id))
        except IntegrityError:
            _LOGGER.warning("backup_default_task_conflict")

    async def _dispatch_one(self, task_id: int, now: datetime) -> tuple[str, str | None]:
        """派发单个到期任务（独立短锁与事务）。

        Args:
            task_id: 任务主键。
            now: 本轮基准时刻（UTC naive）。

        Returns:
            tuple[str, str | None]: （结果 `dispatched/skipped/failed`，失败异常类名）。
        """
        lock_key = backup_task_lock_key(task_id)
        try:
            token = await self._lock.acquire(lock_key, ttl=BACKUP_TASK_LOCK_TTL, wait=0.0)
        except Exception as exc:
            _LOGGER.warning("backup_task_dispatch_lock_unavailable", task_id=task_id, error_type=type(exc).__name__)
            return "failed", type(exc).__name__
        if token is None:
            try:
                await self._skip_due(task_id, now, reason=_SKIPPED_RUNNING_MESSAGE)
            except Exception as exc:
                _LOGGER.warning("backup_task_dispatch_failed", task_id=task_id, error_type=type(exc).__name__)
                return "failed", type(exc).__name__
            return "skipped", None
        try:
            return await self._dispatch_under_lock(task_id, now)
        finally:
            try:
                await self._lock.release(lock_key, token)
            except Exception as exc:
                _LOGGER.warning(
                    "backup_task_dispatch_lock_release_failed",
                    task_id=task_id,
                    error_type=type(exc).__name__,
                )

    async def _skip_due(self, task_id: int, now: datetime, *, reason: str) -> None:
        """锁被占时推进排期并写 `skipped` 执行记录。

        Args:
            task_id: 任务主键。
            now: 本轮基准时刻（UTC naive）。
            reason: 跳过原因（落 `error_msg`）。
        """
        async with self._uow.begin():
            task = await self._tasks.get(task_id)
            if task is None or task.status != BACKUP_TASK_STATUS_ENABLED:
                return
            upcoming = _next_run_at(task.cron, now)
            if not await self._tasks.claim_due(task_id, next_run_at=upcoming, now=now):
                return
            await self._logs.add(
                SysBackupLog(
                    task_id=task_id,
                    target=task.target,
                    trigger_source=BACKUP_TRIGGER_SCHEDULE,
                    status=BACKUP_LOG_STATUS_SKIPPED,
                    started_at=None,
                    finished_at=now,
                    cost_time=0,
                    error_msg=reason,
                )
            )

    async def _dispatch_under_lock(self, task_id: int, now: datetime) -> tuple[str, str | None]:
        """持锁派发单个任务（抢占 → 执行中检查 / skipped 或建记录提交作业）。

        Args:
            task_id: 任务主键。
            now: 本轮基准时刻（UTC naive）。

        Returns:
            tuple[str, str | None]: （结果，失败异常类名）。
        """
        try:
            async with self._uow.begin():
                task = await self._tasks.get(task_id)
                if task is None or task.status != BACKUP_TASK_STATUS_ENABLED:
                    return "skipped", None
                upcoming = _next_run_at(task.cron, now)
                if not await self._tasks.claim_due(task_id, next_run_at=upcoming, now=now):
                    return "skipped", None
                if await self._logs.has_running(task_id):
                    await self._logs.add(
                        SysBackupLog(
                            task_id=task_id,
                            target=task.target,
                            trigger_source=BACKUP_TRIGGER_SCHEDULE,
                            status=BACKUP_LOG_STATUS_SKIPPED,
                            started_at=None,
                            finished_at=now,
                            cost_time=0,
                            error_msg=_SKIPPED_RUNNING_MESSAGE,
                        )
                    )
                    return "skipped", None
                log = await self._logs.add(
                    SysBackupLog(
                        task_id=task_id,
                        target=task.target,
                        trigger_source=BACKUP_TRIGGER_SCHEDULE,
                        status=BACKUP_LOG_STATUS_RUNNING,
                    )
                )
                log_id = int(log.id)
                payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                    {
                        "task_id": task_id,
                        "log_id": log_id,
                        "idempotency_key": f"backup:schedule:{task_id}:{log_id}",
                        "trigger_source": BACKUP_TRIGGER_SCHEDULE,
                    }
                )
                session = cast("DbSession", self._uow.session)
                await self._runner.submit(
                    session,
                    JobSubmission(
                        job_type=BACKUP_RUN_JOB_TYPE,
                        payload=payload,
                        idempotency_key=f"backup:job:{task_id}:{log_id}",
                    ),
                    tenant_id=None,
                )
            return "dispatched", None
        except Exception as exc:
            _LOGGER.warning("backup_task_dispatch_failed", task_id=task_id, error_type=type(exc).__name__)
            return "failed", type(exc).__name__


def _next_run_at(cron: str, now: datetime) -> datetime:
    """按 cron 计算严格晚于当前时刻的下次到期时间（naive UTC）。

    Args:
        cron: 标准 5 段 cron 表达式。
        now: 当前时刻（naive UTC）。

    Returns:
        datetime: 下次到期时间（naive UTC）。
    """
    return next_fire(parse_cron(cron), now.replace(tzinfo=UTC)).replace(tzinfo=None)
