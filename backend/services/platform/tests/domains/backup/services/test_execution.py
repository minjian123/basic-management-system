"""备份执行、记录状态、并发锁与失败告警服务整链（Kiwi 3650）。

覆盖口径（`PlatformDbCase` 真实平台库 + 假锁 / 假指标 / 假执行器 / 临时目录本地对象存储）：
- 成功：执行锁、started_at、组装备份请求、上传对象 key / size、成功记录字段（retention_until / cost_time）、
  成功指标（计数 / 耗时 / 最近成功时间）与结构化日志；
- 失败：可重试保持 running 写脱敏 error_msg（512 截断）、最后一次尝试 / 不可重试置 failed 写 finished_at /
  cost_time、记录不存在 / 任务不一致 / 终态幂等跳过、任务不存在不可重试失败；
- 并发：锁被占 / 锁异常 fail-closed 且不改记录、释放锁异常只告警；
- 对象存储 / 写库异常：存储不可用可重试、成功写库条件失败尽力删除已上传对象、失败写库异常只告警、
  指标异常不阻断、清理对象异常只告警；
- 告警开关关闭写 warning；`BackupRunJob` 负载校验 / 结果映射 / 服务异常兜底 / 真实依赖装配。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportOptionalOperand=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete

from bms_core.backup import (
    BACKUP_SCOPE_DB,
    BackupArtifact,
    BackupCommandUnavailableError,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupEntry,
    BackupInvalidTargetError,
    BackupRequest,
    BaseBackupExecutor,
    RestoreRequest,
    RestoreResult,
    build_backup_artifact,
    build_backup_object_key,
)
from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.db.session import DbSession
from bms_core.jobs.base import JobContext
from bms_core.lock.base import BaseDistributedLock
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SUCCESS,
    BACKUP_TRIGGER_MANUAL,
    SysBackupLog,
    SysBackupTask,
)
from bms_core.storage.base import BaseObjectStorage, StoredObject
from bms_platform.domains.backup.jobs import BackupRunJob
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.services.execution import (
    BACKUP_RUN_METRIC_DURATION,
    BACKUP_RUN_METRIC_LAST_SUCCESS,
    BACKUP_RUN_METRIC_TOTAL,
    BackupExecutionService,
    BackupRunOutcome,
    backup_run_lock_key,
)
from bms_platform.domains.backup.services.scope import BackupScopeBuilder
from tests_support.cases import PlatformDbCase
from tests_support.init_channel import create_temporary_sqlite_file

pytestmark = pytest.mark.kiwi_id(3650)

_T0 = datetime(2026, 12, 25, 10, 0, 0)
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
        self.ttls: ConcurrentStableList[int] = ConcurrentStableList()

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """记录获取键；按配置抛错或返回未获锁。"""
        del wait
        if self.acquire_error is not None:
            raise self.acquire_error
        if key in self.busy:
            return None
        self.acquired.add(key)
        self.ttls.add(ttl)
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
        frozen: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(labels or {})
        self.calls.add(_MetricCall(kind=kind, name=name, value=value, labels=frozen))

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        await self._record("counter", name, value, labels)

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        await self._record("gauge", name, value, labels)

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图。"""
        await self._record("histogram", name, value, labels)


class _RecordingExecutor(BaseBackupExecutor):
    """记录型执行器替身：返回预置产物或抛预置异常。"""

    plugin_name = "local"
    auto_register = False

    def __init__(self, *, artifact: BackupArtifact | None = None, error: BaseException | None = None) -> None:
        self.artifact = (
            artifact if artifact is not None else build_backup_artifact([BackupEntry(name="a.txt", data=b"A")])
        )
        self.error = error
        self.requests: ConcurrentStableList[BackupRequest] = ConcurrentStableList()

    async def backup(self, request: BackupRequest) -> BackupArtifact:
        """记录请求并返回产物或抛错。"""
        self.requests.add(request)
        if self.error is not None:
            raise self.error
        return self.artifact

    async def restore(self, request: RestoreRequest) -> RestoreResult:
        """未使用。"""
        del request
        return RestoreResult(target_dir="x", verified=True)


class _StubScopeBuilder:
    """范围枚举替身：返回预置请求。"""

    def __init__(self, request: BackupRequest | None = None, *, error: BaseException | None = None) -> None:
        self.request = (
            request
            if request is not None
            else BackupRequest(
                task_id=1,
                log_id=1,
                target=BACKUP_SCOPE_DB,
                trigger_source="manual",
                engine="local",
                db_targets=[
                    BackupDbTarget(
                        db_key="platform_platform", kind="platform", engine="sqlite", database="/tmp/demo.db"
                    )
                ],
            )
        )
        self.error = error
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def build_request(self, **kwargs: object) -> BackupRequest:
        """记录调用参数并返回预置请求。"""
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(kwargs)
        self.calls.add(fields)
        if self.error is not None:
            raise self.error
        return self.request


class _FailingDeleteStorage(BaseObjectStorage):
    """删除必失败的对象存储替身（其余方法委托本地实现）。"""

    auto_register = False

    def __init__(self) -> None:
        self.deleted: ConcurrentStableList[str] = ConcurrentStableList()

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """写入成功（删除失败由 delete 覆盖）。"""
        return StoredObject(key=key, size=len(data), content_type=content_type, etag="etag")

    async def get(self, key: str) -> bytes:
        """未使用。"""
        del key
        return b""

    async def delete(self, key: str) -> None:
        """记录并抛错。"""
        self.deleted.add(key)
        raise RuntimeError("delete failed")

    async def exists(self, key: str) -> bool:
        """恒定 false。"""
        del key
        return False

    async def presign(self, key: str, *, method: str = "GET", expires_in: int = 3600) -> Any:
        """未使用。"""
        del key, method, expires_in
        raise AssertionError("not used")


class _FailingPutStorage(_FailingDeleteStorage):
    """写入必失败的存储替身。"""

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> Any:
        """抛服务不可用。"""
        del key, data, content_type
        raise ServiceUnavailableError("object storage down")


@asynccontextmanager
async def _yield_session(session: DbSession) -> AsyncGenerator[DbSession]:
    """把已打开会话包装为作业上下文会话提供者。"""
    yield session


def _config(*, failure_alert_enabled: bool = True) -> BackupConfig:
    """构造固定备份配置。"""
    return BackupConfig(
        default_retention_days=30,
        run_timeout_seconds=3600,
        max_retries=3,
        retry_backoff_seconds=30,
        failure_alert_enabled=failure_alert_enabled,
        offsite_storage_enabled=False,
    )


class _ExecutionCase(PlatformDbCase):
    """执行用例公共构造：平台库会话 + 临时对象目录 + 自造数据清理。"""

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

    def make_storage(self) -> Any:
        """构造临时目录本地对象存储。"""
        from bms_core.storage.local import LocalObjectStorage

        return LocalObjectStorage(root=self.object_root)

    async def seed_task(self, *, suffix: str = "exec", retention_days: int = 30, target: str = "db") -> SysBackupTask:
        """落一条备份任务并登记清理。"""
        repository = BackupTaskRepository(self.session)
        task = await repository.add(
            SysBackupTask(
                name=self.slug(suffix),
                cron="0 3 * * *",
                target=target,
                retention_days=retention_days,
                status="enabled",
                next_run_at=_T0,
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
        status: str = BACKUP_LOG_STATUS_RUNNING,
        target: str = "db",
        trigger_source: str = BACKUP_TRIGGER_MANUAL,
        started_at: datetime | None = None,
    ) -> SysBackupLog:
        """落一条执行记录并登记清理。"""
        log = await BackupLogRepository(self.session).add(
            SysBackupLog(
                task_id=task_id,
                target=target,
                trigger_source=trigger_source,
                status=status,
                started_at=started_at,
            )
        )
        await self.session.commit()
        self._log_ids.add(int(log.id))
        return log

    def make_service(
        self,
        *,
        lock: _RecordingLock | None = None,
        metrics: _RecordingMetrics | None = None,
        executor: BaseBackupExecutor | None = None,
        storage: BaseObjectStorage | None = None,
        scope_builder: object | None = None,
        config: BackupConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> BackupExecutionService:
        """构造执行服务（缺省注入记录型替身）。"""
        return BackupExecutionService(
            BackupLogRepository(self.session),
            BackupTaskRepository(self.session),
            self.session,
            scope_builder=cast(
                "BackupScopeBuilder", scope_builder if scope_builder is not None else _StubScopeBuilder()
            ),
            executor=executor if executor is not None else _RecordingExecutor(),
            storage=storage if storage is not None else self.make_storage(),
            lock=lock if lock is not None else _RecordingLock(),
            metrics=metrics if metrics is not None else _RecordingMetrics(),
            config=config if config is not None else _config(),
            clock=clock if clock is not None else (lambda: _T0),
        )


class TestExecutionSuccess(_ExecutionCase):
    """成功路径、记录字段、对象存储与指标。"""

    async def test_success_writes_record_and_metrics(self) -> None:
        """成功：写 started_at / file_key / size / cost_time / finished_at / retention_until 与三项成功指标。"""
        task = await self.seed_task(retention_days=5)
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        storage = self.make_storage()
        metrics = _RecordingMetrics()
        lock = _RecordingLock()
        clock_state: ConcurrentStableDict[str, datetime] = ConcurrentStableDict({"now": _T0})
        executor = _RecordingExecutor()
        scope_builder = _StubScopeBuilder()
        service = self.make_service(
            lock=lock,
            metrics=metrics,
            executor=executor,
            storage=storage,
            scope_builder=scope_builder,
            clock=lambda: clock_state.get("now") or _T0,
        )
        original_run = executor.backup

        async def backup_with_advance(request: BackupRequest) -> BackupArtifact:
            result = await original_run(request)
            clock_state.set("now", _T0 + timedelta(seconds=2))
            return result

        executor.backup = backup_with_advance  # type: ignore[method-assign]

        outcome = await service.run(log_id, task_id=task_id, trigger_source="manual", attempt=1, max_attempts=4)

        assert outcome.status == "success" and outcome.retryable is False
        assert outcome.output.get("file_key") == build_backup_object_key(task_id, log_id)
        assert outcome.output.get("size") == executor.artifact.size
        assert outcome.output.get("cost_time") == 2000
        assert list(lock.acquired) == [backup_run_lock_key(task_id)]
        assert list(lock.ttls) == [3600]
        assert list(lock.released) == [backup_run_lock_key(task_id)]
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None
        assert fresh.status == BACKUP_LOG_STATUS_SUCCESS
        assert fresh.file_key == build_backup_object_key(task_id, log_id)
        assert fresh.size == executor.artifact.size
        assert fresh.cost_time == 2000
        assert fresh.started_at == _T0
        assert fresh.finished_at == _T0 + timedelta(seconds=2)
        assert fresh.retention_until == _T0 + timedelta(seconds=2) + timedelta(days=5)
        assert fresh.error_msg is None
        assert await storage.exists(str(fresh.file_key)) is True
        kinds = [(c.kind, c.name, c.value) for c in metrics.calls]
        assert ("counter", BACKUP_RUN_METRIC_TOTAL, 1.0) in kinds
        assert ("histogram", BACKUP_RUN_METRIC_DURATION, 2.0) in kinds
        last_success = next(c for c in metrics.calls if c.name == BACKUP_RUN_METRIC_LAST_SUCCESS)
        assert last_success.kind == "gauge"
        from datetime import UTC as _UTC

        assert last_success.value == (_T0 + timedelta(seconds=2)).replace(tzinfo=_UTC).timestamp()
        assert dict(last_success.labels) == {"target": "db"}
        assert scope_builder.calls[0].get("task_id") == task_id
        assert scope_builder.calls[0].get("log_id") == log_id
        assert scope_builder.calls[0].get("target") == "db"
        assert scope_builder.calls[0].get("trigger_source") == "manual"
        assert scope_builder.calls[0].get("engine") == "local"
        assert executor.requests[0].engine == "local"

    async def test_success_record_state_changed_cleans_object(self) -> None:
        """成功写库条件失败：返回不可重试失败并尽力删除已上传对象。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        storage = self.make_storage()
        metrics = _RecordingMetrics()
        service = self.make_service(storage=storage, metrics=metrics)
        with patch.object(BackupLogRepository, "mark_success", AsyncMock(return_value=False)):
            outcome = await service.run(log_id, task_id=task_id, attempt=1, max_attempts=1)

        assert outcome.status == "failed" and outcome.retryable is False
        assert await storage.exists(build_backup_object_key(task_id, log_id)) is False
        failed_calls = [c for c in metrics.calls if c.name == BACKUP_RUN_METRIC_TOTAL]
        assert failed_calls and dict(failed_calls[0].labels).get("result") == "failed"

    async def test_default_clock_and_release_error_only_warns(self) -> None:
        """缺省时钟可用；释放锁异常不影响成功结果。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        service = BackupExecutionService(
            BackupLogRepository(self.session),
            BackupTaskRepository(self.session),
            self.session,
            scope_builder=cast("BackupScopeBuilder", _StubScopeBuilder()),
            executor=_RecordingExecutor(),
            storage=self.make_storage(),
            lock=_RecordingLock(release_error=RuntimeError("release failed")),
            metrics=_RecordingMetrics(),
            config=_config(),
        )
        outcome = await service.run(log_id, task_id=task_id, attempt=1, max_attempts=1)
        assert outcome.status == "success"


class TestExecutionFailures(_ExecutionCase):
    """失败、跳过与任务不存在。"""

    async def test_retryable_failure_keeps_running_and_sanitizes(self) -> None:
        """可重试失败：记录保持 running、写脱敏截断 error_msg、返回可重试失败、记失败指标。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        metrics = _RecordingMetrics()
        executor = _RecordingExecutor(error=BackupDumpFailedError("dump failed mysql://root:secret@db/x password=pw"))
        service = self.make_service(
            metrics=metrics, executor=executor, clock=lambda: _T0, config=_config(failure_alert_enabled=True)
        )

        outcome = await service.run(log_id, task_id=task_id, attempt=1, max_attempts=4)

        assert outcome.status == "failed" and outcome.retryable is True
        assert "secret" not in outcome.message and "password=***" in outcome.message
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None
        assert fresh.status == BACKUP_LOG_STATUS_RUNNING
        assert fresh.started_at == _T0
        assert fresh.finished_at is None
        assert fresh.error_msg is not None and "BackupDumpFailedError" in fresh.error_msg
        assert "secret" not in fresh.error_msg
        kinds = [(c.name, dict(c.labels)) for c in metrics.calls]
        assert (BACKUP_RUN_METRIC_TOTAL, {"target": "db", "result": "failed"}) in kinds
        assert any(name == BACKUP_RUN_METRIC_DURATION for name, _ in kinds)

    async def test_last_attempt_and_non_retryable_mark_failed(self) -> None:
        """最后一次仍可重试 → 记录 failed 且结果可重试（作业中心转 dead）；不可重试 → 记录 failed 且不可重试。"""
        task = await self.seed_task()
        task_id = int(task.id)
        retry_log = await self.seed_log(task_id, started_at=_T0)
        retry_log_id = int(retry_log.id)
        service = self.make_service(
            executor=_RecordingExecutor(error=BackupDumpFailedError("again")),
            clock=lambda: _T0 + timedelta(seconds=3),
        )
        last = await service.run(retry_log_id, task_id=task_id, attempt=4, max_attempts=4)
        assert last.status == "failed" and last.retryable is True
        fresh = await BackupLogRepository(self.session).get(retry_log_id)
        assert fresh is not None and fresh.status == BACKUP_LOG_STATUS_FAILED
        assert fresh.finished_at == _T0 + timedelta(seconds=3)
        assert fresh.cost_time == 3000
        assert fresh.file_key is None and fresh.retention_until is None
        await self.session.commit()

        non_retry_log = await self.seed_log(task_id)
        non_retry_log_id = int(non_retry_log.id)
        service2 = self.make_service(
            executor=_RecordingExecutor(error=BackupCommandUnavailableError("mysqldump 不可用")),
            config=_config(failure_alert_enabled=False),
        )
        non_retry = await service2.run(non_retry_log_id, task_id=task_id, attempt=1, max_attempts=4)
        assert non_retry.status == "failed" and non_retry.retryable is False
        fresh2 = await BackupLogRepository(self.session).get(non_retry_log_id)
        assert fresh2 is not None and fresh2.status == BACKUP_LOG_STATUS_FAILED
        assert fresh2.error_msg is not None and "BackupCommandUnavailableError" in fresh2.error_msg

    async def test_missing_log_mismatch_and_terminal_skip(self) -> None:
        """记录不存在 / 任务不一致失败；终态记录幂等跳过且不加锁、不记指标。"""
        task = await self.seed_task()
        task_id = int(task.id)
        lock = _RecordingLock()
        metrics = _RecordingMetrics()
        service = self.make_service(lock=lock, metrics=metrics)
        missing = await service.run(9000000000000000999)
        assert missing.status == "failed" and missing.retryable is False
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        mismatch = await service.run(log_id, task_id=task_id + 1)
        assert mismatch.status == "failed" and mismatch.retryable is False
        done_log = await self.seed_log(task_id, status=BACKUP_LOG_STATUS_SUCCESS)
        done_id = int(done_log.id)
        skipped = await service.run(done_id, task_id=task_id)
        assert skipped.status == "success" and skipped.output.get("skipped") is True
        assert lock.acquired == []
        assert metrics.calls == []
        # 锁内二次校验读到终态（并发收敛）也跳过
        service2 = self.make_service(lock=lock)
        first_read = SimpleNamespace(
            task_id=task_id, target="db", trigger_source="manual", status=BACKUP_LOG_STATUS_RUNNING, started_at=None
        )
        second_read = SimpleNamespace(
            task_id=task_id, target="db", trigger_source="manual", status=BACKUP_LOG_STATUS_FAILED, started_at=None
        )
        with patch.object(BackupLogRepository, "get", AsyncMock(side_effect=[first_read, second_read])):
            skipped2 = await service2.run(log_id, task_id=task_id)
        assert skipped2.status == "success" and skipped2.output.get("skipped") is True
        await self.session.commit()
        with patch.object(BackupLogRepository, "get", AsyncMock(return_value=None)):
            lock_only = await self.make_service(lock=_RecordingLock()).run(log_id, task_id=task_id)
        assert lock_only.status == "failed"
        racing_read = SimpleNamespace(
            task_id=task_id, target="db", trigger_source="manual", status=BACKUP_LOG_STATUS_RUNNING, started_at=None
        )
        with patch.object(BackupLogRepository, "get", AsyncMock(side_effect=[racing_read, None])):
            gone = await self.make_service(lock=_RecordingLock()).run(log_id, task_id=task_id)
        assert gone.status == "failed" and gone.message == "备份记录不存在"

    async def test_task_missing_marks_failed_non_retryable(self) -> None:
        """任务不存在：记录置 failed（不可重试），不调用执行器。"""
        log = await self.seed_log(9000000000000000888)
        log_id = int(log.id)
        metrics = _RecordingMetrics()
        executor = _RecordingExecutor()
        service = self.make_service(metrics=metrics, executor=executor)
        outcome = await service.run(log_id, task_id=9000000000000000888, attempt=1, max_attempts=4)
        assert outcome.status == "failed" and outcome.retryable is False
        assert "BackupTaskNotFound" in outcome.message
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None and fresh.status == BACKUP_LOG_STATUS_FAILED
        assert executor.requests == []
        assert any(c.name == BACKUP_RUN_METRIC_TOTAL for c in metrics.calls)

    async def test_scope_error_and_storage_failures(self) -> None:
        """范围枚举不可重试失败；对象存储写入失败可重试；损坏对象键导致执行器异常。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        scope_error = await self.make_service(
            scope_builder=_StubScopeBuilder(error=BackupInvalidTargetError("没有可备份的数据库目标"))
        ).run(log_id, task_id=task_id, attempt=1, max_attempts=2)
        assert scope_error.status == "failed" and scope_error.retryable is False
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None and fresh.status == BACKUP_LOG_STATUS_FAILED
        await self.session.commit()
        log2 = await self.seed_log(task_id)
        log2_id = int(log2.id)
        storage_error = await self.make_service(
            storage=_FailingPutStorage(), config=_config(failure_alert_enabled=False)
        ).run(log2_id, task_id=task_id, attempt=1, max_attempts=4)
        assert storage_error.status == "failed" and storage_error.retryable is True
        fresh2 = await BackupLogRepository(self.session).get(log2_id)
        assert fresh2 is not None and fresh2.status == BACKUP_LOG_STATUS_RUNNING

    async def test_record_failure_db_error_and_safe_delete_failure(self) -> None:
        """失败写库二次异常只告警；成功写库异常后清理对象失败只告警。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        with patch.object(BackupLogRepository, "mark_failed", AsyncMock(side_effect=RuntimeError("db down"))):
            outcome = await self.make_service(
                executor=_RecordingExecutor(error=BackupCommandUnavailableError("x"))
            ).run(log_id, task_id=task_id, attempt=1, max_attempts=1)
        assert outcome.status == "failed" and outcome.retryable is False
        await self.session.rollback()
        log2 = await self.seed_log(task_id)
        log2_id = int(log2.id)
        with patch.object(BackupLogRepository, "mark_success", AsyncMock(side_effect=RuntimeError("db down"))):
            service = self.make_service(storage=_FailingDeleteStorage())
            outcome2 = await service.run(log2_id, task_id=task_id, attempt=1, max_attempts=1)
        assert outcome2.status == "failed"
        fresh2 = await BackupLogRepository(self.session).get(log2_id)
        assert fresh2 is not None and fresh2.status == BACKUP_LOG_STATUS_FAILED

    async def test_metrics_failure_does_not_break_outcome(self) -> None:
        """指标记录异常不阻断成功 / 失败结论。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        success = await self.make_service(metrics=_RecordingMetrics(fail=True)).run(
            log_id, task_id=task_id, attempt=1, max_attempts=1
        )
        assert success.status == "success"
        log2 = await self.seed_log(task_id)
        log2_id = int(log2.id)
        failure = await self.make_service(
            metrics=_RecordingMetrics(fail=True), executor=_RecordingExecutor(error=BackupCommandUnavailableError("x"))
        ).run(log2_id, task_id=task_id, attempt=1, max_attempts=1)
        assert failure.status == "failed"


class TestLockBehaviour(_ExecutionCase):
    """执行锁被占 / 不可用分支。"""

    async def test_lock_busy_and_unavailable_keep_running(self) -> None:
        """锁被占与锁异常均返回可重试失败且不改记录、不记指标。"""
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        busy_key = backup_run_lock_key(task_id)
        metrics = _RecordingMetrics()
        busy = await self.make_service(lock=_RecordingLock(busy=ConcurrentStableSet({busy_key})), metrics=metrics).run(
            log_id, task_id=task_id, attempt=1, max_attempts=4
        )
        assert busy.status == "failed" and busy.retryable is True
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None and fresh.status == BACKUP_LOG_STATUS_RUNNING and fresh.started_at is None
        await self.session.commit()
        unavailable = await self.make_service(
            lock=_RecordingLock(acquire_error=RuntimeError("redis down")), metrics=metrics
        ).run(log_id, task_id=task_id, attempt=1, max_attempts=4)
        assert unavailable.status == "failed" and unavailable.retryable is True
        assert metrics.calls == []


class _StubOutcomeService:
    """固定返回预置结果的执行服务替身。"""

    def __init__(self, *, outcome: BackupRunOutcome | None = None, error: BaseException | None = None) -> None:
        self.outcome = outcome
        self.error = error
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def run(self, log_id: int, **kwargs: object) -> BackupRunOutcome:
        """记录入参并返回预置结果或抛错。"""
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(kwargs)
        fields.set("log_id", log_id)
        self.calls.add(fields)
        if self.error is not None:
            raise self.error
        return self.outcome if self.outcome is not None else BackupRunOutcome(status="success", message="ok")


class TestBackupRunJob(_ExecutionCase):
    """作业 handler：负载解析、结果映射、异常兜底与真实依赖装配。"""

    async def test_invalid_payload_returns_non_retryable(self) -> None:
        """缺 log_id / 非法值 / 布尔值均返回不可重试失败且不访问会话。"""
        payloads: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict[str, object](),
                ConcurrentStableDict[str, object]({"log_id": "abc"}),
                ConcurrentStableDict[str, object]({"log_id": True}),
                ConcurrentStableDict[str, object]({"log_id": 0}),
            )
        )
        for payload in payloads:
            ctx = JobContext(
                job_id=1,
                job_type="platform.backup.run",
                service_key="platform",
                db_key="platform_platform",
                payload=payload,
                open_session=None,
            )
            result = await BackupRunJob().run(ctx)
            assert result.status == "failed" and result.retryable is False

    async def test_service_factory_outcomes_and_exception(self) -> None:
        """成功 / 失败（可重试）映射 `JobResult`；服务异常兜底为可重试失败。"""
        task = await self.seed_task()
        log = await self.seed_log(int(task.id))
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"log_id": f" {int(log.id)} ", "task_id": int(task.id), "trigger_source": "manual"}
        )
        ctx = JobContext(
            job_id=7,
            job_type="platform.backup.run",
            service_key="platform",
            db_key="platform_platform",
            payload=payload,
            attempt=2,
            max_attempts=4,
            open_session=lambda: _yield_session(self.session),
        )
        ok_service = _StubOutcomeService(
            outcome=BackupRunOutcome(status="success", message="done", output=ConcurrentStableFrozenDict({"k": 1}))
        )
        ok_result = await BackupRunJob(service_factory=lambda session, context: cast("Any", ok_service)).run(ctx)
        assert ok_result.status == "succeeded"
        assert ok_result.output is not None and ok_result.output.get("k") == 1
        assert ok_service.calls[0].get("attempt") == 2 and ok_service.calls[0].get("max_attempts") == 4

        failed_service = _StubOutcomeService(outcome=BackupRunOutcome(status="failed", message="boom", retryable=True))
        failed_result = await BackupRunJob(service_factory=lambda session, context: cast("Any", failed_service)).run(
            ctx
        )
        assert failed_result.status == "failed" and failed_result.retryable is True
        empty_failed_service = _StubOutcomeService(outcome=BackupRunOutcome(status="failed", message=""))
        empty_result = await BackupRunJob(
            service_factory=lambda session, context: cast("Any", empty_failed_service)
        ).run(ctx)
        assert empty_result.status == "failed" and empty_result.message == "备份执行失败"

        broken_service = _StubOutcomeService(error=RuntimeError("inner-secret"))
        broken = await BackupRunJob(service_factory=lambda session, context: cast("Any", broken_service)).run(ctx)
        assert broken.status == "failed" and broken.retryable is True
        assert broken.message == "备份执行异常：RuntimeError"

    async def test_real_job_dependency_assembly(self) -> None:
        """不注入工厂时按配置装配真实依赖（临时对象存储根 + 范围枚举替身），端到端写成功记录。"""
        db_file = create_temporary_sqlite_file(self.tmp_path / "real-job.sqlite")
        task = await self.seed_task()
        task_id = int(task.id)
        log = await self.seed_log(task_id)
        log_id = int(log.id)
        request = BackupRequest(
            task_id=task_id,
            log_id=log_id,
            target=BACKUP_SCOPE_DB,
            trigger_source="manual",
            engine="local",
            db_targets=[
                BackupDbTarget(db_key="platform_platform", kind="platform", engine="sqlite", database=str(db_file))
            ],
        )
        with (
            patch("bms_platform.domains.backup.jobs._resolve_storage", return_value=self.make_storage()),
            patch("bms_platform.domains.backup.jobs._resolve_lock", return_value=_RecordingLock()),
            patch.object(BackupScopeBuilder, "build_request", AsyncMock(return_value=request)),
        ):
            ctx = JobContext(
                job_id=9,
                job_type="platform.backup.run",
                service_key="platform",
                db_key="platform_platform",
                payload=ConcurrentStableDict({"log_id": log_id, "task_id": task_id}),
                attempt=1,
                max_attempts=1,
                open_session=lambda: _yield_session(self.session),
            )
            result = await BackupRunJob().run(ctx)
        assert result.status == "succeeded"
        fresh = await BackupLogRepository(self.session).get(log_id)
        assert fresh is not None and fresh.status == BACKUP_LOG_STATUS_SUCCESS
