"""备份任务调度派发服务整链（Kiwi 3648）：到期扫描 / 条件抢占 / skipped / 失败继续。

覆盖口径（`PlatformDbCase` 真实平台库 + 假锁 / 假 runner / 固定时钟）：
- 只扫描启用、未软删、到期或 `next_run_at` 为空的任务；
- 抢占推进 `next_run_at` / `last_run_at`，写 `running` 记录并提交 `platform.backup.run`；
- 已有 `running` 或短锁被占写 `skipped` 记录并推进排期，不提交作业；
- 抢占失败（并发 / 已停用）计 skipped 不写记录；
- 作业提交失败事务回滚（含抢占排期与记录），计入 failures 并继续其余任务；
- 锁获取异常计入 failed；批次上限；连续派发不重复；响应字段不泄露敏感信息。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select, update

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.db.session import DbSession
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.lock.base import BaseDistributedLock
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SKIPPED,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupDispatchResult
from bms_platform.domains.backup.services.dispatch import BACKUP_DISPATCH_BATCH_SIZE, BackupDispatchService
from bms_platform.domains.backup.services.task import backup_task_lock_key
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3648)

_FIXED_NOW = datetime(2026, 12, 25, 10, 0, 0)
"""固定基准时刻（UTC naive）。"""


class _RecordingLock(BaseDistributedLock):
    """记录型分布式锁替身。"""

    auto_register = False

    def __init__(
        self,
        *,
        busy: ConcurrentStableSet[str] | None = None,
        acquire_error: BaseException | None = None,
        release_error: BaseException | None = None,
    ) -> None:
        self.busy = busy if busy is not None else ConcurrentStableSet()
        self.acquire_error = acquire_error
        self.release_error = release_error
        self.acquired: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """记录获取键；按配置抛错或返回未获锁。"""
        del ttl, wait
        if self.acquire_error is not None:
            raise self.acquire_error
        if key in self.busy:
            return None
        self.acquired.add(key)
        return "token"

    async def release(self, key: str, token: str) -> bool:
        """记录释放键；按配置抛错。"""
        del token
        if self.release_error is not None:
            raise self.release_error
        self.released.add(key)
        return True

    async def extend(self, key: str, token: str, *, ttl: int = 30) -> bool:
        """未使用。"""
        del key, token, ttl
        return True


class _RecordingRunner:
    """作业提交器替身：记录提交规格并返回假作业，可配置失败。"""

    auto_register = False

    def __init__(self, *, submit_error: BaseException | None = None) -> None:
        self.submit_error = submit_error
        self.submissions: ConcurrentStableList[JobSubmission] = ConcurrentStableList()
        self.tenant_ids: ConcurrentStableList[int | None] = ConcurrentStableList()
        self._next_id = 9000000000000000201

    async def submit(
        self,
        session: DbSession,
        submission: JobSubmission,
        *,
        tenant_id: int | None = None,
    ) -> Any:
        """记录提交并返回假作业主键。"""
        del session
        if self.submit_error is not None:
            raise self.submit_error
        self.submissions.add(submission)
        self.tenant_ids.add(tenant_id)
        job_id = self._next_id
        self._next_id += 1
        return SimpleNamespace(id=job_id)


class _DispatchCase(PlatformDbCase):
    """派发用例公共构造：平台库会话 + 假依赖 + 自造数据收尾清理。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """硬删自造执行记录与任务。"""
        try:
            if self._task_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(tuple(self._task_ids))))
                await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(tuple(self._task_ids))))
            await self.session.commit()
        finally:
            await super().cleanup_layer()

    def make_service(
        self,
        *,
        lock: _RecordingLock | None = None,
        runner: object | None = None,
        clock_now: datetime = _FIXED_NOW,
        batch_size: int = BACKUP_DISPATCH_BATCH_SIZE,
    ) -> BackupDispatchService:
        """构造派发服务（缺省注入记录型替身）。"""
        return BackupDispatchService(
            BackupTaskRepository(self.session),
            BackupLogRepository(self.session),
            self.uow,
            runner=cast("JobRunner", runner if runner is not None else _RecordingRunner()),
            lock=lock if lock is not None else _RecordingLock(),
            clock=lambda: clock_now,
            batch_size=batch_size,
        )

    async def seed_task(
        self,
        *,
        suffix: str,
        cron: str = "0 3 * * *",
        status: str = BACKUP_TASK_STATUS_ENABLED,
        next_run_at: datetime | None = _FIXED_NOW,
        target: str = "db",
        deleted: bool = False,
    ) -> SysBackupTask:
        """直接落一条任务并登记清理。"""
        task = SysBackupTask(
            name=self.slug(suffix),
            cron=cron,
            target=target,
            retention_days=30,
            status=status,
            next_run_at=next_run_at,
            last_run_at=None,
        )
        if deleted:
            task.deleted_at = _FIXED_NOW
        session = self.session
        repository = BackupTaskRepository(session)
        stored = await repository.add(task)
        await self.session.commit()
        self._task_ids.add(int(stored.id))
        return stored

    async def logs_for(self, task_id: int) -> ConcurrentStableList[SysBackupLog]:
        """取某任务全部执行记录（按主键升序）。"""
        result = await self.session.execute(
            select(SysBackupLog).where(SysBackupLog.task_id == task_id).order_by(SysBackupLog.id.asc())
        )
        return ConcurrentStableList(result.scalars().all())

    async def reload_task(self, task_id: int) -> SysBackupTask | None:
        """按主键重取任务。"""
        return await BackupTaskRepository(self.session).get(task_id)

    def only_due(self, task_ids: ConcurrentStableList[int]) -> Any:
        """隔离本轮候选：仅让指定任务参与扫描（防 xdist 并行共享库互串）。"""
        own_ids = tuple(task_ids)
        session = self.session

        async def list_due(
            self: BackupTaskRepository, *, now: datetime, limit: int
        ) -> ConcurrentStableList[SysBackupTask]:
            del self
            rows: ConcurrentStableList[SysBackupTask] = ConcurrentStableList()
            for task_id in own_ids:
                result = await session.execute(select(SysBackupTask).where(SysBackupTask.id == task_id))
                task = result.scalar_one_or_none()
                if task is None or task.status != BACKUP_TASK_STATUS_ENABLED or task.deleted_at is not None:
                    continue
                if task.next_run_at is not None and task.next_run_at > now:
                    continue
                rows.add(task)
            ordered = rows.sorted(
                key=lambda item: (
                    item.next_run_at is not None,
                    item.next_run_at or now,
                    int(item.id),
                )
            )
            return ConcurrentStableList(ordered[:limit])

        return patch.object(BackupTaskRepository, "list_due", list_due)


class TestDispatchScanAndSuccess(_DispatchCase):
    """扫描范围 / 抢占 / 成功派发 / 连续不重复。"""

    async def test_dispatches_only_due_enabled_tasks_and_skips_others(self) -> None:
        """只派发启用且到期 / 空排期任务；停用 / 未到期 / 软删不进入候选。"""
        due = await self.seed_task(suffix="due", next_run_at=_FIXED_NOW)
        null_due = await self.seed_task(suffix="null_due", next_run_at=None)
        future = await self.seed_task(suffix="future", next_run_at=datetime(2026, 12, 26, 10, 0, 0))
        disabled = await self.seed_task(suffix="disabled", status=BACKUP_TASK_STATUS_DISABLED, next_run_at=_FIXED_NOW)
        deleted = await self.seed_task(suffix="deleted", deleted=True, next_run_at=_FIXED_NOW)
        own_ids = ConcurrentStableList(
            (int(due.id), int(null_due.id), int(future.id), int(disabled.id), int(deleted.id))
        )
        repo = BackupTaskRepository(self.session)
        all_due = await repo.list_due(now=_FIXED_NOW, limit=100)
        due_ids = {int(item.id) for item in all_due}
        assert int(due.id) in due_ids and int(null_due.id) in due_ids
        assert int(future.id) not in due_ids
        assert int(disabled.id) not in due_ids and int(deleted.id) not in due_ids
        await self.session.rollback()
        runner = _RecordingRunner()
        lock = _RecordingLock()
        service = self.make_service(runner=runner, lock=lock)

        with self.only_due(own_ids):
            result = await service.dispatch()

        assert result.scanned == 2
        assert result.dispatched == 2
        assert result.skipped == 0 and result.failed == 0
        assert list(result.failures) == []
        assert len(runner.submissions) == 2
        assert list(runner.tenant_ids) == [None, None]
        log = (await self.logs_for(int(due.id)))[0]
        null_log = (await self.logs_for(int(null_due.id)))[0]
        assert log.status == BACKUP_LOG_STATUS_RUNNING
        assert log.trigger_source == BACKUP_TRIGGER_SCHEDULE
        assert log.target == "db"
        assert log.started_at is None
        submitted_keys = {item.idempotency_key for item in runner.submissions}
        assert f"backup:job:{due.id}:{log.id}" in submitted_keys
        assert f"backup:job:{null_due.id}:{null_log.id}" in submitted_keys
        fresh = await self.reload_task(int(due.id))
        assert fresh is not None
        assert fresh.last_run_at == _FIXED_NOW
        assert fresh.next_run_at == datetime(2026, 12, 26, 3, 0, 0)
        assert set(lock.acquired) == {backup_task_lock_key(int(due.id)), backup_task_lock_key(int(null_due.id))}
        assert set(lock.released) == set(lock.acquired)

    async def test_second_dispatch_does_not_duplicate(self) -> None:
        """派发后 next_run_at 推进，连续第二轮 scanned=0。"""
        task = await self.seed_task(suffix="once")
        runner = _RecordingRunner()
        service = self.make_service(runner=runner)
        own_ids = ConcurrentStableList((int(task.id),))

        with self.only_due(own_ids):
            first = await service.dispatch()
            second = await service.dispatch()

        assert first.dispatched == 1
        assert second.scanned == 0 and second.dispatched == 0
        assert len(runner.submissions) == 1

    async def test_batch_size_limits_candidates(self) -> None:
        """候选按 batch_size 截断。"""
        first = await self.seed_task(suffix="b1")
        second = await self.seed_task(suffix="b2")
        runner = _RecordingRunner()
        service = self.make_service(runner=runner, batch_size=1)
        own_ids = ConcurrentStableList((int(first.id), int(second.id)))

        with self.only_due(own_ids):
            result = await service.dispatch()

        assert result.scanned == 1 and result.dispatched == 1
        assert len(runner.submissions) == 1


class TestDispatchConflictAndFailure(_DispatchCase):
    """冲突 / skipped / 失败继续 / 锁与释放异常。"""

    async def test_existing_running_writes_skipped_and_advances(self) -> None:
        """已有 running 记录：写 skipped 记录并推进排期，不提交作业。"""
        task = await self.seed_task(suffix="running")
        session = self.session
        await BackupLogRepository(session).add(
            SysBackupLog(
                task_id=int(task.id),
                target="db",
                trigger_source=BACKUP_TRIGGER_SCHEDULE,
                status=BACKUP_LOG_STATUS_RUNNING,
            )
        )
        await self.session.commit()
        runner = _RecordingRunner()

        with self.only_due(ConcurrentStableList((int(task.id),))):
            result = await self.make_service(runner=runner).dispatch()

        assert result.dispatched == 0 and result.skipped == 1
        assert len(runner.submissions) == 0
        logs = await self.logs_for(int(task.id))
        assert len(logs) == 2
        skipped = logs[1]
        assert skipped.status == BACKUP_LOG_STATUS_SKIPPED
        assert skipped.trigger_source == BACKUP_TRIGGER_SCHEDULE
        assert skipped.error_msg == "同任务执行中"
        assert skipped.finished_at == _FIXED_NOW and skipped.cost_time == 0
        fresh = await self.reload_task(int(task.id))
        assert fresh is not None and fresh.next_run_at == datetime(2026, 12, 26, 3, 0, 0)

    async def test_lock_busy_writes_skipped_and_advances(self) -> None:
        """短锁被占：写 skipped 记录并推进排期，不提交作业。"""
        task = await self.seed_task(suffix="locked")
        lock = _RecordingLock(busy=ConcurrentStableSet((backup_task_lock_key(int(task.id)),)))
        runner = _RecordingRunner()

        with self.only_due(ConcurrentStableList((int(task.id),))):
            result = await self.make_service(lock=lock, runner=runner).dispatch()

        assert result.skipped == 1 and result.dispatched == 0
        logs = await self.logs_for(int(task.id))
        assert len(logs) == 1 and logs[0].status == BACKUP_LOG_STATUS_SKIPPED
        fresh = await self.reload_task(int(task.id))
        assert fresh is not None and fresh.next_run_at == datetime(2026, 12, 26, 3, 0, 0)

    async def test_lock_busy_skip_failure_counts_failed(self) -> None:
        """锁被占但 skipped 落库异常：计 failed 并记录异常类名。"""
        task = await self.seed_task(suffix="lock_fail")
        lock = _RecordingLock(busy=ConcurrentStableSet((backup_task_lock_key(int(task.id)),)))
        service = self.make_service(lock=lock)

        with (
            self.only_due(ConcurrentStableList((int(task.id),))),
            patch.object(service, "_skip_due", side_effect=RuntimeError("skip failed")),
        ):
            result = await service.dispatch()

        assert result.failed == 1 and result.skipped == 0
        assert result.failures[0].task_id == int(task.id)
        assert result.failures[0].error == "RuntimeError"

    async def test_lock_error_counts_failed(self) -> None:
        """锁获取异常计入 failed，不中断后续任务。"""
        first = await self.seed_task(suffix="lockerr_a")
        second = await self.seed_task(suffix="lockerr_b")
        lock = _RecordingLock(acquire_error=OSError("redis down"))
        runner = _RecordingRunner()
        own_ids = ConcurrentStableList((int(first.id), int(second.id)))

        with self.only_due(own_ids):
            result = await self.make_service(lock=lock, runner=runner).dispatch()

        assert result.scanned == 2 and result.failed == 2 and result.dispatched == 0
        assert {item.task_id for item in result.failures} == {int(first.id), int(second.id)}
        assert {item.error for item in result.failures} == {"OSError"}
        assert len(runner.submissions) == 0

    async def test_submit_failure_rolls_back_and_continues(self) -> None:
        """某任务提交失败：事务回滚（排期与记录不变），其余任务继续。"""
        first = await self.seed_task(suffix="fail_a")
        second = await self.seed_task(suffix="fail_b")
        first_id = int(first.id)
        second_id = int(second.id)
        runner = _RecordingRunner()

        calls = 0

        async def flaky_submit(session: DbSession, submission: JobSubmission, *, tenant_id: int | None = None) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("job submit failed")
            return await runner.submit(session, submission, tenant_id=tenant_id)

        service = self.make_service(runner=SimpleNamespace(submit=flaky_submit))

        with self.only_due(ConcurrentStableList((first_id, second_id))):
            result = await service.dispatch()

        assert result.scanned == 2 and result.dispatched == 1 and result.failed == 1
        assert result.failures[0].error == "RuntimeError"
        fresh_first = await self.reload_task(first_id)
        assert fresh_first is not None and fresh_first.next_run_at == _FIXED_NOW
        assert len(await self.logs_for(first_id)) == 0
        fresh_second = await self.reload_task(second_id)
        assert fresh_second is not None and fresh_second.next_run_at == datetime(2026, 12, 26, 3, 0, 0)

    async def test_claim_failure_and_disabled_before_claim(self) -> None:
        """抢占失败（并发 / 已停用）计 skipped 且不写记录；停用任务在锁内也为 skipped。"""
        task = await self.seed_task(suffix="claim_lost")
        task_id = int(task.id)

        async def claim_false(
            self: BackupTaskRepository, task_id: int, *, next_run_at: datetime, now: datetime
        ) -> bool:
            del self, task_id, next_run_at, now
            return False

        with (
            self.only_due(ConcurrentStableList((task_id,))),
            patch.object(BackupTaskRepository, "claim_due", claim_false),
        ):
            result = await self.make_service().dispatch()

        assert result.scanned == 1 and result.skipped == 1 and result.dispatched == 0
        assert len(await self.logs_for(task_id)) == 0
        await self.session.rollback()

        disabled = await self.seed_task(suffix="disabled_mid")
        disabled_id = int(disabled.id)
        service = self.make_service()

        async def list_due_override(
            self: BackupTaskRepository, *, now: datetime, limit: int
        ) -> ConcurrentStableList[SysBackupTask]:
            del now, limit
            row = await self.get(disabled_id)
            return ConcurrentStableList((row,)) if row is not None else ConcurrentStableList()

        await self.session.execute(
            update(SysBackupTask).where(SysBackupTask.id == disabled_id).values(status=BACKUP_TASK_STATUS_DISABLED)
        )
        await self.session.commit()
        with patch.object(BackupTaskRepository, "list_due", list_due_override):
            disabled_result = await service.dispatch()
        assert disabled_result.scanned == 1 and disabled_result.skipped == 1

    async def test_lock_release_failure_still_counts_dispatched(self) -> None:
        """释放锁异常只告警，不影响 dispatched 计数。"""
        task = await self.seed_task(suffix="release_fail")
        task_id = int(task.id)
        lock = _RecordingLock(release_error=OSError("release down"))

        with self.only_due(ConcurrentStableList((task_id,))):
            result = await self.make_service(lock=lock).dispatch()

        assert result.dispatched == 1
        assert await self.reload_task(task_id) is not None

    def test_dispatch_schema(self) -> None:
        """派发结果模型可构造。"""
        result = BackupDispatchResult(
            scanned=0,
            dispatched=0,
            skipped=0,
            failed=0,
            failures=ConcurrentStableList(),
        )
        assert result.scanned == 0

    async def test_default_clock_dispatch(self) -> None:
        """未注入时钟时使用默认 UTC 时钟执行派发。"""
        service = BackupDispatchService(
            BackupTaskRepository(self.session),
            BackupLogRepository(self.session),
            self.uow,
            runner=cast("JobRunner", _RecordingRunner()),
            lock=_RecordingLock(),
        )

        with self.only_due(ConcurrentStableList()):
            result = await service.dispatch()

        assert isinstance(result, BackupDispatchResult)
        assert result.scanned == 0


class TestDispatchLockBusySkipEdge(_DispatchCase):
    """锁被占跳过时的边界分支（任务已被删 / 抢占失败）。"""

    async def test_lock_busy_with_missing_or_unchanged_task(self) -> None:
        """锁被占时若任务已不存在或抢占失败：不写 skipped 记录，仍计 skipped。"""
        task = await self.seed_task(suffix="busy_gone")
        task_id = int(task.id)
        lock = _RecordingLock(busy=ConcurrentStableSet((backup_task_lock_key(task_id),)))
        service = self.make_service(lock=lock)

        with (
            self.only_due(ConcurrentStableList((task_id,))),
            patch.object(BackupTaskRepository, "get", return_value=None),
        ):
            missing = await service.dispatch()
        assert missing.skipped == 1
        assert len(await self.logs_for(task_id)) == 0
        await self.session.rollback()

        async def claim_false(
            self: BackupTaskRepository, task_id: int, *, next_run_at: datetime, now: datetime
        ) -> bool:
            del self, task_id, next_run_at, now
            return False

        with (
            self.only_due(ConcurrentStableList((task_id,))),
            patch.object(BackupTaskRepository, "claim_due", claim_false),
        ):
            lost = await service.dispatch()
        assert lost.skipped == 1
        assert len(await self.logs_for(task_id)) == 0
