"""备份清理与超时回收服务整链（Kiwi 3650）。

覆盖口径（`PlatformDbCase` 真实平台库 + 临时目录本地存储 + 假指标 + 固定时钟）：
- 超时 `running` 回收：按 `coalesce(started_at, created_at)` 与 `run_timeout_seconds` 阈值，收敛 `failed`
  写「执行超时回收」与耗时，不触碰非超时 / 非 running；
- 过期产物清理：仅清理 `success` + 未清理 + `retention_until <= now` + 有 `file_key` 的记录，删除对象后
  条件回填 `disposed_at`，其余跳过；单条失败继续其余并计入失败；并发回填未命中不重复计数；
- 分批与批上限（自然耗尽 / 满批 / 失败即停）；指标成功 / 失败与指标异常只告警；
- `BackupCleanupJob`：负载 `batch_limit` 解析、结果映射、异常兜底与真实依赖装配。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportOptionalOperand=false, reportUnknownArgumentType=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, update

from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import get_settings
from bms_core.db.session import DbSession
from bms_core.jobs.base import JobContext
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SUCCESS,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_core.storage.base import BaseObjectStorage, PresignedUrl, StoredObject
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.backup.jobs import BackupCleanupJob
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.services.cleanup import (
    BACKUP_CLEANUP_METRIC,
    BACKUP_TIMEOUT_MESSAGE,
    BackupCleanupOutcome,
    BackupCleanupService,
)
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3650)

_NOW = datetime(2025, 6, 1, 10, 0, 0)
"""固定基准时刻（UTC naive；早于共享库既有测试数据的创建时间，避免超时回收误扫其它用例记录）。"""


@dataclass(frozen=True)
class _MetricCall:
    """记录到的一次指标写入。"""

    kind: str
    name: str
    value: float
    labels: ConcurrentStableFrozenDict[str, str]


class _RecordingMetrics(BaseMetrics):
    """记录型指标替身。"""

    auto_register = False

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: ConcurrentStableList[_MetricCall] = ConcurrentStableList()

    async def _record(self, kind: str, name: str, value: float, labels: MetricLabels | None) -> None:
        if self.fail:
            raise RuntimeError("metrics down")
        self.calls.add(_MetricCall(kind=kind, name=name, value=value, labels=ConcurrentStableFrozenDict(labels or {})))

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        await self._record("counter", name, value, labels)

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        await self._record("gauge", name, value, labels)

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图。"""
        await self._record("histogram", name, value, labels)


class _SelectiveDeleteStorage(BaseObjectStorage):
    """按 key 选择性失败的存储替身（其余 key 委托本地存储删除）。"""

    auto_register = False

    def __init__(self, delegate: LocalObjectStorage, *, fail_keys: ConcurrentStableSet[str] | None = None) -> None:
        self.delegate = delegate
        self.fail_keys = fail_keys if fail_keys is not None else ConcurrentStableSet()
        self.deleted: ConcurrentStableList[str] = ConcurrentStableList()

    async def delete(self, key: str) -> None:
        """指定 key 抛错，其余委托删除。"""
        if key in self.fail_keys:
            raise RuntimeError("delete failed")
        self.deleted.add(key)
        await self.delegate.delete(key)

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """委托写入。"""
        return await self.delegate.put(key, data, content_type=content_type)

    async def get(self, key: str) -> bytes:
        """委托读取。"""
        return await self.delegate.get(key)

    async def exists(self, key: str) -> bool:
        """委托存在判定。"""
        return await self.delegate.exists(key)

    async def presign(self, key: str, *, method: str = "GET", expires_in: int = 3600) -> PresignedUrl:
        """委托预签名。"""
        return await self.delegate.presign(key, method=method, expires_in=expires_in)


@asynccontextmanager
async def _yield_session(session: DbSession) -> AsyncGenerator[DbSession]:
    """把已打开会话包装为作业上下文会话提供者。"""
    yield session


def _config(*, run_timeout_seconds: int = 3600) -> BackupConfig:
    """构造固定备份配置。"""
    return BackupConfig(
        default_retention_days=30,
        run_timeout_seconds=run_timeout_seconds,
        max_retries=3,
        retry_backoff_seconds=30,
        failure_alert_enabled=True,
        offsite_storage_enabled=False,
    )


class _ScopedLogRepository(BackupLogRepository):
    """只返回本用例任务记录的仓储替身（隔离共享库上并行用例的清理候选）。"""

    def __init__(self, session: DbSession, task_ids: ConcurrentStableList[int]) -> None:
        super().__init__(session)
        self._task_ids = task_ids

    async def list_running_before(self, cutoff: datetime, *, limit: int) -> ConcurrentStableList[SysBackupLog]:
        """仅保留本用例任务且不超过上限的超时 running 候选。"""
        rows = await super().list_running_before(cutoff, limit=max(limit * 20, 1000))
        return self._filter(rows, limit)

    async def list_expired_success(self, now: datetime, *, limit: int) -> ConcurrentStableList[SysBackupLog]:
        """仅保留本用例任务且不超过上限的过期成功候选。"""
        rows = await super().list_expired_success(now, limit=max(limit * 20, 1000))
        return self._filter(rows, limit)

    def _filter(self, rows: ConcurrentStableList[SysBackupLog], limit: int) -> ConcurrentStableList[SysBackupLog]:
        """按任务归属过滤并截断到批上限。"""
        filtered: ConcurrentStableList[SysBackupLog] = ConcurrentStableList()
        for row in rows:
            if int(row.task_id) not in self._task_ids:
                continue
            filtered.add(row)
            if len(filtered) >= limit:
                break
        return filtered


class _CleanupCase(PlatformDbCase):
    """清理用例公共构造。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._log_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self.object_root = self.tmp_path / "objects"
        self.object_root.mkdir(parents=True, exist_ok=True)

    async def cleanup_layer(self) -> None:
        """硬删自造执行记录与任务。"""
        try:
            if self._task_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(tuple(self._task_ids))))
                await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(tuple(self._task_ids))))
            if self._log_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.id.in_(tuple(self._log_ids))))
            await self.session.commit()
        finally:
            await super().cleanup_layer()

    def make_storage(self) -> LocalObjectStorage:
        """临时目录本地对象存储。"""
        return LocalObjectStorage(root=self.object_root)

    async def seed_task(self, *, suffix: str = "cleanup") -> SysBackupTask:
        """落一条备份任务并登记清理。"""
        task = await BackupTaskRepository(self.session).add(
            SysBackupTask(
                name=self.slug(suffix),
                cron="0 3 * * *",
                target="db",
                retention_days=30,
                status="enabled",
                next_run_at=_NOW,
                last_run_at=None,
            )
        )
        await self.session.commit()
        self._task_ids.add(int(task.id))
        return task

    async def seed_log(
        self,
        task_id: int,
        *,
        status: str = BACKUP_LOG_STATUS_SUCCESS,
        started_at: datetime | None = None,
        created_at: datetime | None = None,
        file_key: str | None = None,
        retention_until: datetime | None = None,
        disposed_at: datetime | None = None,
        size: int | None = None,
    ) -> SysBackupLog:
        """落一条执行记录并登记清理。"""
        log = SysBackupLog(
            task_id=task_id,
            target="db",
            trigger_source=BACKUP_TRIGGER_SCHEDULE,
            status=status,
            file_key=file_key,
            size=size,
            retention_until=retention_until,
            disposed_at=disposed_at,
            started_at=started_at,
        )
        stored = await BackupLogRepository(self.session).add(log)
        if created_at is not None:
            # ORM `before_insert` 统一回填 created_at，测试造历史行需落库后显式更正
            await self.session.execute(
                update(SysBackupLog).where(SysBackupLog.id == int(stored.id)).values(created_at=created_at)
            )
        await self.session.commit()
        if created_at is not None:
            await self.session.refresh(stored)
            await self.session.commit()
        self._log_ids.add(int(stored.id))
        return stored

    def make_service(
        self,
        *,
        storage: BaseObjectStorage | None = None,
        metrics: _RecordingMetrics | None = None,
        config: BackupConfig | None = None,
        batch_size: int = 200,
        clock: Any = None,
    ) -> BackupCleanupService:
        """构造清理服务。"""
        return BackupCleanupService(
            _ScopedLogRepository(self.session, self._task_ids),
            self.session,
            storage=storage if storage is not None else self.make_storage(),
            metrics=metrics if metrics is not None else _RecordingMetrics(),
            config=config if config is not None else _config(),
            clock=clock if clock is not None else (lambda: _NOW),
            batch_size=batch_size,
        )


class TestCleanupExpired(_CleanupCase):
    """过期产物清理与指标。"""

    async def test_cleanup_removes_expired_object_and_marks_disposed(self) -> None:
        """仅清理过期成功记录：删对象 + 回填 disposed_at；未到期 / 无 key / 已清理 / 失败记录跳过。"""
        task = await self.seed_task()
        storage = self.make_storage()
        expired_key = "bms:global:backups:1/1.tar.gz"
        await storage.put(expired_key, b"old")
        expired = await self.seed_log(
            int(task.id),
            file_key=expired_key,
            retention_until=_NOW - timedelta(seconds=1),
        )
        future = await self.seed_log(
            int(task.id), file_key="bms:global:backups:1/2.tar.gz", retention_until=_NOW + timedelta(days=1)
        )
        no_key = await self.seed_log(int(task.id), file_key=None, retention_until=_NOW - timedelta(days=1))
        disposed = await self.seed_log(
            int(task.id),
            file_key="bms:global:backups:1/3.tar.gz",
            retention_until=_NOW - timedelta(days=1),
            disposed_at=_NOW - timedelta(hours=1),
        )
        failed = await self.seed_log(
            int(task.id),
            status=BACKUP_LOG_STATUS_FAILED,
            file_key="bms:global:backups:1/4.tar.gz",
            retention_until=_NOW - timedelta(days=1),
        )
        metrics = _RecordingMetrics()

        outcome = await self.make_service(storage=storage, metrics=metrics).run()

        assert (outcome.reclaimed, outcome.scanned, outcome.disposed, outcome.failed, outcome.batches) == (
            0,
            1,
            1,
            0,
            1,
        )
        assert "清理 1 个" in outcome.message
        assert await storage.exists(expired_key) is False
        fresh = await BackupLogRepository(self.session).get(int(expired.id))
        assert fresh is not None and fresh.disposed_at == _NOW
        for row, expected in ((future, None), (no_key, None), (disposed, _NOW - timedelta(hours=1)), (failed, None)):
            checked = await BackupLogRepository(self.session).get(int(row.id))
            assert checked is not None and checked.disposed_at == expected
        assert [(c.kind, c.name, c.value) for c in metrics.calls] == [("counter", BACKUP_CLEANUP_METRIC, 1.0)]
        assert dict(metrics.calls[0].labels) == {"result": "success"}

    async def test_cleanup_failure_continues_and_stops_batch(self) -> None:
        """单条删除失败计 failed、继续其余条目，当前批结束后停止本轮并记失败指标。"""
        task = await self.seed_task()
        storage = self.make_storage()
        bad_key = "bms:global:backups:1/bad.tar.gz"
        good_key = "bms:global:backups:1/good.tar.gz"
        await storage.put(bad_key, b"bad")
        await storage.put(good_key, b"good")
        bad = await self.seed_log(int(task.id), file_key=bad_key, retention_until=_NOW - timedelta(days=1))
        good = await self.seed_log(int(task.id), file_key=good_key, retention_until=_NOW - timedelta(days=1))
        selective = _SelectiveDeleteStorage(storage, fail_keys=ConcurrentStableSet({bad_key}))
        metrics = _RecordingMetrics()

        outcome = await self.make_service(storage=selective, metrics=metrics).run()

        assert (outcome.scanned, outcome.disposed, outcome.failed, outcome.batches) == (2, 1, 1, 1)
        fresh_bad = await BackupLogRepository(self.session).get(int(bad.id))
        fresh_good = await BackupLogRepository(self.session).get(int(good.id))
        assert fresh_bad is not None and fresh_bad.disposed_at is None
        assert fresh_good is not None and fresh_good.disposed_at == _NOW
        assert dict(metrics.calls[0].labels) == {"result": "failed"}

    async def test_cleanup_batches_and_conditional_mark(self) -> None:
        """多批清理直至不满批；`mark_disposed` 条件未命中不重复计数；`batch_limit` 非法回落缺省。"""
        task = await self.seed_task()
        storage = self.make_storage()
        for index in range(3):
            key = f"bms:global:backups:1/{index}.tar.gz"
            await storage.put(key, b"x")
            await self.seed_log(int(task.id), file_key=key, retention_until=_NOW - timedelta(days=1))
        metrics = _RecordingMetrics()
        service = self.make_service(storage=storage, metrics=metrics, batch_size=2)
        outcome = await service.run(batch_limit=0)
        assert (outcome.scanned, outcome.disposed, outcome.failed, outcome.batches) == (3, 3, 0, 2)
        # 条件回填未命中（并发已清理）不计失败也不计 disposed
        key = "bms:global:backups:1/race.tar.gz"
        await storage.put(key, b"r")
        await self.seed_log(int(task.id), file_key=key, retention_until=_NOW - timedelta(days=1))
        with patch.object(BackupLogRepository, "mark_disposed", AsyncMock(return_value=False)):
            raced = await self.make_service(storage=storage, metrics=_RecordingMetrics()).run()
        assert (raced.scanned, raced.disposed, raced.failed) == (1, 0, 0)

    async def test_cleanup_max_batches_exhaustion_and_empty(self) -> None:
        """单轮批数上限耗尽自然结束；无候选记录直接结束且不记失败。"""
        task = await self.seed_task()
        empty = await self.make_service().run()
        assert (empty.scanned, empty.disposed, empty.failed, empty.batches) == (0, 0, 0, 0)
        storage = self.make_storage()
        for index in range(3):
            key = f"bms:global:backups:1/m{index}.tar.gz"
            await storage.put(key, b"m")
            await self.seed_log(int(task.id), file_key=key, retention_until=_NOW - timedelta(days=1))
        with patch("bms_platform.domains.backup.services.cleanup.BACKUP_CLEANUP_MAX_BATCHES", 1):
            outcome = await self.make_service(storage=storage, batch_size=2).run()
        assert (outcome.scanned, outcome.disposed, outcome.batches) == (2, 2, 1)

    async def test_metrics_failure_does_not_break_cleanup(self) -> None:
        """指标异常只告警，不影响清理结果。"""
        task = await self.seed_task()
        storage = self.make_storage()
        key = "bms:global:backups:1/metrics.tar.gz"
        await storage.put(key, b"x")
        await self.seed_log(int(task.id), file_key=key, retention_until=_NOW - timedelta(days=1))
        outcome = await self.make_service(storage=storage, metrics=_RecordingMetrics(fail=True)).run()
        assert (outcome.scanned, outcome.disposed, outcome.failed) == (1, 1, 0)


class TestTimeoutReclaim(_CleanupCase):
    """超时 running 回收。"""

    async def test_reclaim_by_started_at_or_created_at(self) -> None:
        """超阈值 running 收敛 failed 写超时回收与耗时；近期 running / 非 running 不动；条件未命中不计数。"""
        task = await self.seed_task()
        task_id = int(task.id)
        stale_started = await self.seed_log(
            task_id,
            status=BACKUP_LOG_STATUS_RUNNING,
            started_at=_NOW - timedelta(seconds=7200),
            created_at=_NOW - timedelta(seconds=7200),
        )
        stale_created = await self.seed_log(
            task_id,
            status=BACKUP_LOG_STATUS_RUNNING,
            started_at=None,
            created_at=_NOW - timedelta(seconds=7200),
        )
        recent = await self.seed_log(
            task_id,
            status=BACKUP_LOG_STATUS_RUNNING,
            started_at=_NOW - timedelta(seconds=60),
            created_at=_NOW - timedelta(seconds=60),
        )
        failed = await self.seed_log(
            task_id,
            status=BACKUP_LOG_STATUS_FAILED,
            started_at=_NOW - timedelta(seconds=7200),
        )
        config = _config(run_timeout_seconds=3600)

        outcome = await self.make_service(config=config).run()

        assert (outcome.reclaimed, outcome.scanned, outcome.failed) == (2, 0, 0)
        for row in (stale_started, stale_created):
            fresh = await BackupLogRepository(self.session).get(int(row.id))
            assert fresh is not None
            assert fresh.status == BACKUP_LOG_STATUS_FAILED
            assert fresh.error_msg == BACKUP_TIMEOUT_MESSAGE
            assert fresh.finished_at == _NOW
            assert fresh.cost_time == 7200 * 1000
        fresh_recent = await BackupLogRepository(self.session).get(int(recent.id))
        assert fresh_recent is not None and fresh_recent.status == BACKUP_LOG_STATUS_RUNNING
        fresh_failed = await BackupLogRepository(self.session).get(int(failed.id))
        assert fresh_failed is not None and fresh_failed.error_msg is None
        await self.session.commit()
        await self.seed_log(
            task_id,
            status=BACKUP_LOG_STATUS_RUNNING,
            started_at=_NOW - timedelta(seconds=7200),
            created_at=_NOW - timedelta(seconds=7200),
        )
        with patch.object(BackupLogRepository, "mark_timeout_reclaimed", AsyncMock(return_value=False)):
            raced = await self.make_service(config=config).run()
        assert raced.reclaimed == 0


class _StubCleanupService:
    """固定返回预置清理结果的服务替身。"""

    def __init__(self, *, outcome: BackupCleanupOutcome | None = None, error: BaseException | None = None) -> None:
        self.outcome = outcome
        self.error = error
        self.calls: ConcurrentStableList[int | None] = ConcurrentStableList()

    async def run(self, *, batch_limit: int | None = None) -> BackupCleanupOutcome:
        """记录批上限并返回结果或抛错。"""
        self.calls.add(batch_limit)
        if self.error is not None:
            raise self.error
        if self.outcome is not None:
            return self.outcome
        return BackupCleanupOutcome(reclaimed=0, scanned=0, disposed=0, failed=0, message="ok")


class TestBackupCleanupJob(_CleanupCase):
    """清理作业 handler：负载解析、结果映射、异常兜底与真实依赖装配。"""

    async def test_job_outcomes_and_payload(self) -> None:
        """批上限合法 / 非法解析；成功与部分失败映射；服务异常兜底。"""
        task = await self.seed_task()
        await self.seed_log(int(task.id))
        ctx = JobContext(
            job_id=11,
            job_type="platform.backup.cleanup",
            service_key="platform",
            db_key="platform_platform",
            payload=ConcurrentStableDict({"batch_limit": " 5 "}),
            open_session=lambda: _yield_session(self.session),
        )
        service = _StubCleanupService()
        ok = await BackupCleanupJob(service_factory=lambda session, context: cast("Any", service)).run(ctx)
        assert ok.status == "succeeded" and ok.output is not None and ok.output.get("failed") == 0
        assert list(service.calls) == [5]
        bad_limit = JobContext(
            job_id=12,
            job_type="platform.backup.cleanup",
            service_key="platform",
            db_key="platform_platform",
            payload=ConcurrentStableDict({"batch_limit": "abc"}),
            open_session=lambda: _yield_session(self.session),
        )
        failed_service = _StubCleanupService(
            outcome=BackupCleanupOutcome(reclaimed=1, scanned=2, disposed=1, failed=1, batches=1, message="partial")
        )
        partial = await BackupCleanupJob(service_factory=lambda session, context: cast("Any", failed_service)).run(
            bad_limit
        )
        assert partial.status == "failed" and partial.retryable is True
        assert failed_service.calls == [None]
        broken = _StubCleanupService(error=RuntimeError("boom"))
        broken_result = await BackupCleanupJob(service_factory=lambda session, context: cast("Any", broken)).run(ctx)
        assert broken_result.status == "failed" and broken_result.retryable is True
        assert broken_result.message == "备份清理异常：RuntimeError"

    async def test_job_real_dependency_assembly_empty_scan(self) -> None:
        """不注入工厂时按配置装配真实依赖（绑定临时对象存储根，扫描结果替身为空避免触碰共享对象）。"""
        task = await self.seed_task()
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_FAILED)
        settings = get_settings()
        self.monkeypatch.setitem(settings.storage.options, "root", str(self.object_root))
        empty_logs: ConcurrentStableList[SysBackupLog] = ConcurrentStableList()
        with (
            patch.object(BackupLogRepository, "list_running_before", AsyncMock(return_value=empty_logs)),
            patch.object(BackupLogRepository, "list_expired_success", AsyncMock(return_value=empty_logs)),
        ):
            ctx = JobContext(
                job_id=13,
                job_type="platform.backup.cleanup",
                service_key="platform",
                db_key="platform_platform",
                payload=ConcurrentStableDict(),
                open_session=lambda: _yield_session(self.session),
            )
            result = await BackupCleanupJob().run(ctx)
        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output.get("scanned") == 0
        assert int(task.id) > 0 and int(log.id) > 0
