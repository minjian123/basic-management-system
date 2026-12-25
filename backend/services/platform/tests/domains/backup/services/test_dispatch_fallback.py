"""备份派发默认每日全量兜底（05_03；Kiwi 3651）。

覆盖口径：
- `ensure_default=False` 保持 05_01 纯派发语义，不创建兜底任务；
- 存在启用任务（含未到期）不兜底；
- 无启用任务时创建默认「每日全量备份」任务（名称 / cron / 目标 / 保留期 / 备注 / 启用 / 立即到期）并立即派发；
- 同名默认任务被停用时重新启用并保留现有配置；
- 并发唯一键冲突（`IntegrityError`）吞掉不阻断；
- 首次检查无启用、事务内复查已有启用时直接跳过（不重复创建）。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.session import DbSession
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.lock.base import BaseDistributedLock
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupDispatchResult
from bms_platform.domains.backup.services.dispatch import (
    DEFAULT_BACKUP_TASK_CRON,
    DEFAULT_BACKUP_TASK_NAME,
    DEFAULT_BACKUP_TASK_REMARK,
    BackupDispatchService,
)
from bms_platform.domains.backup.services.task import backup_task_lock_key
from tests_support.cases import PlatformDbCase

pytestmark = [
    pytest.mark.kiwi_id(3651),
    pytest.mark.xdist_group("backup_dispatch_fallback"),
]

_FIXED_NOW = datetime(2026, 12, 25, 10, 0, 0)
"""固定基准时刻（UTC naive）。"""


class _RecordingLock(BaseDistributedLock):
    """记录型分布式锁替身。"""

    auto_register = False

    def __init__(self, *, busy: ConcurrentStableSet[str] | None = None) -> None:
        self.busy = busy if busy is not None else ConcurrentStableSet()
        self.acquired: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """记录获取的键；命中占用返回 None。"""
        del ttl, wait
        if key in self.busy:
            return None
        self.acquired.add(key)
        return "token"

    async def release(self, key: str, token: str) -> bool:
        """记录释放的键。"""
        del token
        self.released.add(key)
        return True

    async def extend(self, key: str, token: str, *, ttl: int = 30) -> bool:
        """未使用。"""
        del key, token, ttl
        return True


class _RecordingRunner:
    """作业提交器替身：记录提交规格并返回假作业。"""

    auto_register = False

    def __init__(self) -> None:
        self.submissions: ConcurrentStableList[JobSubmission] = ConcurrentStableList()
        self.tenant_ids: ConcurrentStableList[int | None] = ConcurrentStableList()
        self._next_id = 9000000000000000301

    async def submit(
        self,
        session: DbSession,
        submission: JobSubmission,
        *,
        tenant_id: int | None = None,
    ) -> Any:
        """记录提交并返回假作业主键。"""
        del session
        self.submissions.add(submission)
        self.tenant_ids.add(tenant_id)
        job_id = self._next_id
        self._next_id += 1
        return SimpleNamespace(id=job_id)


class _FallbackCase(PlatformDbCase):
    """兜底用例公共构造：隔离本人自造数据与全局默认任务。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        await self._purge_default_task()

    async def cleanup_layer(self) -> None:
        """硬删自造记录 / 任务与默认任务（避免污染共享平台库）。"""
        try:
            await self._purge_default_task()
            if self._task_ids:
                ids = tuple(self._task_ids)
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(ids)))
                await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(ids)))
            await self.session.commit()
        finally:
            await super().cleanup_layer()

    async def _purge_default_task(self) -> None:
        """清理全局默认任务及其执行记录（本文件串行持有）。"""
        rows = (
            (await self.session.execute(select(SysBackupTask).where(SysBackupTask.name == DEFAULT_BACKUP_TASK_NAME)))
            .scalars()
            .all()
        )
        ids = tuple(int(item.id) for item in rows)
        if ids:
            await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(ids)))
            await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(ids)))
        await self.session.commit()

    def make_service(
        self,
        *,
        runner: _RecordingRunner | None = None,
        lock: _RecordingLock | None = None,
        clock_now: datetime = _FIXED_NOW,
    ) -> BackupDispatchService:
        """构造派发服务（固定时钟与记录型替身）。"""
        return BackupDispatchService(
            BackupTaskRepository(self.session),
            BackupLogRepository(self.session),
            self.uow,
            runner=cast("JobRunner", runner if runner is not None else _RecordingRunner()),
            lock=lock if lock is not None else _RecordingLock(),
            clock=lambda: clock_now,
        )

    async def seed_task(
        self,
        suffix: str,
        *,
        name: str | None = None,
        cron: str = "0 3 * * *",
        target: str = "db",
        retention_days: int = 30,
        status: str = BACKUP_TASK_STATUS_ENABLED,
        next_run_at: datetime | None = _FIXED_NOW,
        remark: str | None = None,
    ) -> SysBackupTask:
        """直接落一条任务并登记清理。"""
        task = SysBackupTask(
            name=name if name is not None else self.slug(suffix),
            cron=cron,
            target=target,
            retention_days=retention_days,
            status=status,
            next_run_at=next_run_at,
            last_run_at=None,
            remark=remark,
        )
        session = self.session
        stored = await BackupTaskRepository(session).add(task)
        await self.session.commit()
        self._task_ids.add(int(stored.id))
        return stored

    async def task_by_name(self, name: str) -> SysBackupTask | None:
        """按名称取未软删任务。"""
        result = await self.session.execute(
            select(SysBackupTask).where(SysBackupTask.name == name, SysBackupTask.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def logs_for(self, task_id: int) -> ConcurrentStableList[SysBackupLog]:
        """取某任务全部执行记录（按主键升序）。"""
        result = await self.session.execute(
            select(SysBackupLog).where(SysBackupLog.task_id == task_id).order_by(SysBackupLog.id.asc())
        )
        return ConcurrentStableList(result.scalars().all())

    def only_names(self, names: ConcurrentStableFrozenList[str]) -> Any:
        """隔离本轮扫描候选：仅按任务名匹配指定任务（防并行共享库互串）。"""
        session = self.session

        async def list_due(
            self: BackupTaskRepository, *, now: datetime, limit: int
        ) -> ConcurrentStableList[SysBackupTask]:
            del self
            result = await session.execute(
                select(SysBackupTask).where(
                    SysBackupTask.name.in_(names),
                    SysBackupTask.status == BACKUP_TASK_STATUS_ENABLED,
                    SysBackupTask.deleted_at.is_(None),
                )
            )
            rows = ConcurrentStableList(
                item for item in result.scalars().all() if item.next_run_at is None or item.next_run_at <= now
            )
            ordered = rows.sorted(
                key=lambda item: (
                    item.next_run_at is not None,
                    item.next_run_at or now,
                    int(item.id),
                )
            )
            return ConcurrentStableList(ordered[:limit])

        return patch.object(BackupTaskRepository, "list_due", list_due)


class TestDispatchFallback(_FallbackCase):
    """派发兜底各分支。"""

    async def test_ensure_default_false_never_creates_default(self) -> None:
        """开关关闭时保持纯派发：不创建默认任务。"""
        runner = _RecordingRunner()
        service = self.make_service(runner=runner)

        with self.only_names(ConcurrentStableFrozenList()):
            result = await service.dispatch()

        assert isinstance(result, BackupDispatchResult)
        assert result.scanned == 0 and result.dispatched == 0
        assert await self.task_by_name(DEFAULT_BACKUP_TASK_NAME) is None

    async def test_existing_enabled_task_skips_fallback(self) -> None:
        """已有启用任务（即使未到期）时不兜底创建默认任务。"""
        enabled = await self.seed_task("fbl_enabled", next_run_at=datetime(2026, 12, 26, 10, 0, 0))

        with self.only_names(ConcurrentStableFrozenList((enabled.name,))):
            result = await self.make_service().dispatch(ensure_default=True)

        assert result.scanned == 0 and result.dispatched == 0
        assert await self.task_by_name(DEFAULT_BACKUP_TASK_NAME) is None

    async def test_creates_default_task_and_dispatches_immediately(self) -> None:
        """无启用任务：创建默认任务并立即派发；第二轮不重复创建。"""
        expected_retention = (await BackupConfig.load(None)).default_retention_days
        runner = _RecordingRunner()
        lock = _RecordingLock()
        service = self.make_service(runner=runner, lock=lock)

        async def no_enabled(self: BackupTaskRepository) -> bool:
            del self
            return False

        with (
            patch.object(BackupTaskRepository, "has_enabled", no_enabled),
            self.only_names(ConcurrentStableFrozenList((DEFAULT_BACKUP_TASK_NAME,))),
        ):
            first = await service.dispatch(ensure_default=True)

        assert first.scanned == 1 and first.dispatched == 1
        assert first.skipped == 0 and first.failed == 0
        default_task = await self.task_by_name(DEFAULT_BACKUP_TASK_NAME)
        assert default_task is not None
        assert default_task.cron == DEFAULT_BACKUP_TASK_CRON
        assert default_task.target == "db"
        assert default_task.retention_days == expected_retention
        assert default_task.status == BACKUP_TASK_STATUS_ENABLED
        assert default_task.remark == DEFAULT_BACKUP_TASK_REMARK
        assert default_task.last_run_at == _FIXED_NOW
        assert default_task.next_run_at == datetime(2026, 12, 26, 2, 0, 0)
        logs = await self.logs_for(int(default_task.id))
        assert len(logs) == 1
        assert logs[0].status == BACKUP_LOG_STATUS_RUNNING
        assert logs[0].trigger_source == BACKUP_TRIGGER_SCHEDULE
        assert logs[0].target == "db"
        assert len(runner.submissions) == 1
        assert list(runner.tenant_ids) == [None]
        submission = runner.submissions[0]
        assert submission.job_type == "platform.backup.run"
        assert int(str(submission.payload.get("task_id"))) == int(default_task.id)
        assert int(str(submission.payload.get("log_id"))) == int(logs[0].id)
        lock_key = backup_task_lock_key(int(default_task.id))
        assert list(lock.acquired) == [lock_key] and list(lock.released) == [lock_key]
        await self.session.rollback()

        with self.only_names(ConcurrentStableFrozenList((DEFAULT_BACKUP_TASK_NAME,))):
            second = await service.dispatch(ensure_default=True)
        assert second.scanned == 0 and second.dispatched == 0
        rows = (
            (await self.session.execute(select(SysBackupTask).where(SysBackupTask.name == DEFAULT_BACKUP_TASK_NAME)))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert len(runner.submissions) == 1

    async def test_reenables_disabled_default_and_keeps_config(self) -> None:
        """同名默认任务被停用：重新启用并保留原 cron / 目标 / 保留期 / 备注。"""
        task = await self.seed_task(
            "fbl_default",
            name=DEFAULT_BACKUP_TASK_NAME,
            cron="30 4 * * *",
            target="minio",
            retention_days=77,
            status=BACKUP_TASK_STATUS_DISABLED,
            next_run_at=None,
            remark="运营改过",
        )

        async def no_enabled(self: BackupTaskRepository) -> bool:
            del self
            return False

        runner = _RecordingRunner()
        with (
            patch.object(BackupTaskRepository, "has_enabled", no_enabled),
            self.only_names(ConcurrentStableFrozenList((DEFAULT_BACKUP_TASK_NAME,))),
        ):
            result = await self.make_service(runner=runner).dispatch(ensure_default=True)

        assert result.scanned == 1 and result.dispatched == 1
        refreshed = await BackupTaskRepository(self.session).get(int(task.id))
        assert refreshed is not None
        assert refreshed.status == BACKUP_TASK_STATUS_ENABLED
        assert refreshed.cron == "30 4 * * *"
        assert refreshed.target == "minio"
        assert refreshed.retention_days == 77
        assert refreshed.remark == "运营改过"
        assert refreshed.last_run_at == _FIXED_NOW
        assert refreshed.next_run_at == datetime(2026, 12, 26, 4, 30, 0)
        logs = await self.logs_for(int(task.id))
        assert len(logs) == 1 and logs[0].target == "minio"
        assert len(runner.submissions) == 1

    async def test_enabled_check_returns_without_creation(self) -> None:
        """事务内判定已有启用任务：直接返回不创建默认任务，也不执行后续写入。"""
        with (
            patch.object(BackupTaskRepository, "has_enabled", self._always_bool(True)),
            patch.object(BackupTaskRepository, "add", side_effect=AssertionError("不应写入默认任务")),
            self.only_names(ConcurrentStableFrozenList((DEFAULT_BACKUP_TASK_NAME,))),
        ):
            result = await self.make_service().dispatch(ensure_default=True)

        assert result.scanned == 0 and result.dispatched == 0
        assert await self.task_by_name(DEFAULT_BACKUP_TASK_NAME) is None

    async def test_integrity_conflict_is_swallowed(self) -> None:
        """并发建默认任务触发唯一键冲突：吞掉异常记告警，本轮正常返回。"""

        def conflict(self: BackupTaskRepository, task: SysBackupTask) -> Any:
            del self, task
            raise IntegrityError("INSERT", {}, Exception("duplicate"))

        with (
            patch.object(BackupTaskRepository, "has_enabled", self._always_bool(False)),
            patch.object(BackupTaskRepository, "get_by_name", self._missing_task()),
            patch.object(BackupTaskRepository, "add", conflict),
            self.only_names(ConcurrentStableFrozenList((DEFAULT_BACKUP_TASK_NAME,))),
        ):
            result = await self.make_service().dispatch(ensure_default=True)

        assert result.scanned == 0 and result.dispatched == 0 and result.failed == 0
        assert await self.task_by_name(DEFAULT_BACKUP_TASK_NAME) is None

    def _always_bool(self, value: bool) -> Any:
        """构造固定返回布尔值的异步方法替身。"""

        async def fn(self: BackupTaskRepository) -> bool:
            del self
            return value

        return fn

    def _missing_task(self) -> Any:
        """构造固定返回 None 的 get_by_name 替身。"""

        async def fn(self: BackupTaskRepository, name: str) -> SysBackupTask | None:
            del self, name
            return None

        return fn
