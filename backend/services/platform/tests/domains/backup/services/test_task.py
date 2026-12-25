"""备份任务配置与手动触发服务整链（Kiwi 3648）：CRUD / 校验 / 乐观锁 / 幂等 / 并发 / 限流 / 占位 handler。

覆盖口径：
- 服务层经真实平台库（`PlatformDbCase`）覆盖创建（默认保留期 / 校验 / 重名 94001 / 唯一键兜底）、
  列表筛选排序、修改与启停（乐观锁 10004 / 按需重算 next_run_at / 改名判重 / 不存在 10002）；
- 手动触发覆盖成功落记录 + 更新 last_run_at + 提交作业、停用可触发、任务不存在、执行中 94002、
  短锁被占 94002 / 锁不可用 10012 / 释放失败告警、幂等键结果回放 / 处理中 / 失败释放 / 存储异常 /
  保存失败告警、限流 10005、提交失败事务回滚；
- 占位 handler 覆盖成功收敛 failed / 缺失或非法 log_id / 不存在记录 / 错误摘要 512 截断。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from bms_core.config.backup_config import DEFAULT_RETENTION_DAYS_KEY
from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import (
    BackupAlreadyRunningError,
    BackupTaskExistsError,
    ConcurrentConflictError,
    NotFoundError,
    ParamError,
    RateLimitError,
    RedisUnavailableError,
    TaskCronInvalidError,
)
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.jobs.base import JobContext, JobResult
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.lock.base import BaseDistributedLock
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_TARGET_MINIO,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_MANUAL,
    SysBackupLog,
    SysBackupTask,
)
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_platform.domains.backup.jobs import BACKUP_PLACEHOLDER_MESSAGE, BackupRunJob
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import (
    BackupTaskCreateRequest,
    BackupTaskItem,
    BackupTaskUpdateRequest,
)
from bms_platform.domains.backup.services.task import (
    BACKUP_RUN_JOB_TYPE,
    BACKUP_TRIGGER_RATE_LIMIT,
    BACKUP_TRIGGER_RATE_WINDOW,
    BackupTaskService,
    backup_task_lock_key,
)
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3648)

_FIXED_NOW = datetime(2026, 12, 25, 10, 0, 0)
"""固定基准时刻（UTC naive）。"""


class _MapSource:
    """配置源替身：按映射返回命中键值。"""

    def __init__(self, values: ConcurrentStableFrozenDict[str, str] | None = None) -> None:
        self.values: ConcurrentStableDict[str, str] = (
            ConcurrentStableDict(values) if values is not None else ConcurrentStableDict()
        )

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """返回命中键值。"""
        hits: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self.values:
                hits.set(key, self.values[key])
        return hits


def _source(values: ConcurrentStableFrozenDict[str, str] | None = None) -> BaseConfigSource:
    """把配置源替身转为契约类型。"""
    return cast("BaseConfigSource", _MapSource(values))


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
        """记录获取的键；按配置抛错或返回未获锁。"""
        del ttl, wait
        if self.acquire_error is not None:
            raise self.acquire_error
        if key in self.busy:
            return None
        self.acquired.add(key)
        return "token"

    async def release(self, key: str, token: str) -> bool:
        """记录释放的键；按配置抛错。"""
        del token
        if self.release_error is not None:
            raise self.release_error
        self.released.add(key)
        return True

    async def extend(self, key: str, token: str, *, ttl: int = 30) -> bool:
        """未使用。"""
        del key, token, ttl
        return True


class _IdempotencyProbe(IdempotencyStore):
    """幂等存储替身：支持内存自动去重、固定返回与故障注入。"""

    auto_register = False

    def __init__(
        self,
        *,
        begin_result: bool | None = None,
        cached: ConcurrentStableDict[str, object] | None = None,
        begin_error: BaseException | None = None,
        load_error: BaseException | None = None,
        save_error: BaseException | None = None,
        release_error: BaseException | None = None,
    ) -> None:
        self._begin_result = begin_result
        self._cached = cached
        self._begin_error = begin_error
        self._load_error = load_error
        self._save_error = save_error
        self._release_error = release_error
        self._store: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.begun: ConcurrentStableList[str] = ConcurrentStableList()
        self.saved: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 86400) -> bool:
        """首次占用（或固定返回 / 抛错）。"""
        del ttl
        if self._begin_error is not None:
            raise self._begin_error
        if self._begin_result is not None:
            return self._begin_result
        if key in self._store:
            return False
        self._store.set(key, None)
        self.begun.add(key)
        return True

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """取首次结果（或固定缓存 / 抛错）。"""
        if self._load_error is not None:
            raise self._load_error
        if self._cached is not None:
            return dict(self._cached)
        value = self._store.get(key)
        if value is None:
            return None
        return dict(cast("Mapping[str, object]", value))

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 86400) -> None:
        """保存首次结果（或抛错）。"""
        del ttl
        if self._save_error is not None:
            raise self._save_error
        stored: ConcurrentStableDict[str, object] = ConcurrentStableDict(payload)
        self.saved.set(key, stored)
        self._store.set(key, stored)

    async def release(self, key: str) -> None:
        """释放幂等键（或抛错）。"""
        if self._release_error is not None:
            raise self._release_error
        self.released.add(key)
        if key in self._store:
            self._store.get_and_remove(key)


class _RecordingLimiter(BaseRateLimiter):
    """限流器替身：记录键与规则，可配置拒绝。"""

    auto_register = False

    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.keys: ConcurrentStableList[str] = ConcurrentStableList()
        self.rules: ConcurrentStableList[RateLimitRule] = ConcurrentStableList()

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """记录并返回配置判定。"""
        self.keys.add(key)
        self.rules.add(rule)
        return RateLimitDecision(
            allowed=self.allowed,
            limit=rule.limit,
            remaining=rule.limit if self.allowed else 0,
            reset_after=rule.window,
        )


class _RecordingRunner:
    """作业提交器替身：记录提交规格并返回假作业记录，可配置失败。"""

    auto_register = False

    def __init__(self, *, submit_error: BaseException | None = None) -> None:
        self.submit_error = submit_error
        self.submissions: ConcurrentStableList[JobSubmission] = ConcurrentStableList()
        self.tenant_ids: ConcurrentStableList[int | None] = ConcurrentStableList()
        self._next_id = 9000000000000000101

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


@asynccontextmanager
async def _yield_session(session: DbSession) -> AsyncGenerator[DbSession]:
    """把已打开会话包装为作业上下文会话提供者。"""
    yield session


class _BackupServiceCase(PlatformDbCase):
    """服务用例公共构造：平台库会话 + 假依赖 + 自造数据收尾清理。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._log_ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """硬删自造执行记录与任务（避免污染共享平台库）。"""
        try:
            if self._task_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(tuple(self._task_ids))))
            if self._log_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.id.in_(tuple(self._log_ids))))
            if self._task_ids:
                await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(tuple(self._task_ids))))
            await self.session.commit()
        finally:
            await super().cleanup_layer()

    def make_service(
        self,
        *,
        config_source: BaseConfigSource | None = None,
        lock: _RecordingLock | None = None,
        idempotency: _IdempotencyProbe | None = None,
        limiter: _RecordingLimiter | None = None,
        runner: _RecordingRunner | None = None,
        clock_now: datetime = _FIXED_NOW,
    ) -> BackupTaskService:
        """构造服务（缺省注入记录型替身）。"""
        session = self.session
        return BackupTaskService(
            BackupTaskRepository(session),
            BackupLogRepository(session),
            self.uow,
            runner=cast("JobRunner", runner if runner is not None else _RecordingRunner()),
            lock=lock if lock is not None else _RecordingLock(),
            idempotency=idempotency if idempotency is not None else _IdempotencyProbe(),
            limiter=limiter if limiter is not None else _RecordingLimiter(),
            config_source=config_source,
            clock=lambda: clock_now,
        )

    async def create_task(
        self,
        service: BackupTaskService | None = None,
        *,
        suffix: str = "task",
        **overrides: object,
    ) -> BackupTaskItem:
        """经服务新增任务并登记收尾清理。"""
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "name": self.slug(suffix),
                "cron": "0 3 * * *",
                "target": "db",
                "status": "enabled",
            }
        )
        for key, value in overrides.items():
            values.set(key, value)
        item = await (service if service is not None else self.make_service()).create(
            BackupTaskCreateRequest(**dict(values))
        )
        self._task_ids.add(int(item.id))
        return item

    async def seed_log(
        self,
        task_id: int,
        *,
        status: str = BACKUP_LOG_STATUS_RUNNING,
        trigger_source: str = BACKUP_TRIGGER_MANUAL,
        target: str = "db",
        error_msg: str | None = None,
    ) -> SysBackupLog:
        """直接落一条执行记录并登记清理。"""
        session = self.session
        log = await BackupLogRepository(session).add(
            SysBackupLog(
                task_id=task_id,
                target=target,
                trigger_source=trigger_source,
                status=status,
                error_msg=error_msg,
            )
        )
        await self.session.commit()
        self._log_ids.add(int(log.id))
        return log

    async def count_logs(self, task_id: int) -> int:
        """统计某任务执行记录数。"""
        result = await self.session.execute(
            select(func.count()).select_from(SysBackupLog).where(SysBackupLog.task_id == task_id)
        )
        return int(result.scalar_one())


class TestTaskCreate(_BackupServiceCase):
    """新增任务：默认保留期 / 时钟排期 / 校验 / 重名。"""

    async def test_create_uses_backup_config_default_retention(self) -> None:
        """省略保留期时经 BackupConfig 取租户值（系统参数），启用算 next_run_at。"""
        source = _source(ConcurrentStableFrozenDict({DEFAULT_RETENTION_DAYS_KEY: "45"}))

        item = await self.create_task(self.make_service(config_source=source), suffix="cfg")

        assert item.retention_days == 45
        assert item.status == BACKUP_TASK_STATUS_ENABLED
        assert item.next_run_at == datetime(2026, 12, 26, 3, 0, 0)
        assert item.last_run_at is None
        assert item.version == 1
        assert item.created_at is not None and item.updated_at is not None

    async def test_create_defaults_and_disabled_task(self) -> None:
        """未注入配置源回落 [backup] 默认 30；停用任务 next_run_at 为空。"""
        item = await self.create_task(suffix="default")
        disabled = await self.create_task(suffix="off", status=BACKUP_TASK_STATUS_DISABLED)

        assert item.retention_days == 30
        assert disabled.retention_days == 30
        assert disabled.next_run_at is None
        assert disabled.status == BACKUP_TASK_STATUS_DISABLED

    async def test_create_validation_errors(self) -> None:
        """名称 / 目标 / 保留期 / 状态 / 备注非法 → 10001；cron 非法 → 20002/70002。"""
        service = self.make_service()
        bad_fields: ConcurrentStableList[tuple[str, object, type[Exception]]] = ConcurrentStableList(
            (
                ("name", "", ParamError),
                ("name", "x" * 129, ParamError),
                ("target", "tape", ParamError),
                ("retention_days", 0, ParamError),
                ("retention_days", 3651, ParamError),
                ("status", "paused", ParamError),
                ("remark", "x" * 4001, ParamError),
                ("cron", "bad cron", TaskCronInvalidError),
                ("cron", "0 0 30 2 *", TaskCronInvalidError),
            )
        )
        for field, value, expected in bad_fields:
            values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                {"name": self.slug("bad"), "cron": "0 3 * * *", "target": "db", "status": "enabled"}
            )
            values.set(field, value)
            with pytest.raises(expected):
                await service.create(BackupTaskCreateRequest(**dict(values)))

    async def test_create_duplicate_name_and_integrity_fallback(self) -> None:
        """同名重复 94001；唯一键冲突兜底同样转 94001。"""
        name = self.slug("dup")
        await self.create_task(suffix="dup")

        with pytest.raises(BackupTaskExistsError) as exc:
            await self.make_service().create(BackupTaskCreateRequest(name=name, cron="0 3 * * *"))

        assert exc.value.code == 94001
        error = IntegrityError("INSERT", {}, Exception("duplicate"))
        with (
            patch.object(BackupTaskRepository, "add", side_effect=error),
            pytest.raises(BackupTaskExistsError) as fallback,
        ):
            await self.make_service().create(BackupTaskCreateRequest(name=self.slug("integrity"), cron="0 3 * * *"))
        assert fallback.value.code == 94001


class TestTaskList(_BackupServiceCase):
    """列表分页 / 筛选 / 固定排序 / 软删不可见。"""

    async def test_page_filters_and_id_desc_order(self) -> None:
        """按名称前缀 / 状态 / 目标筛选，固定 id 倒序，分页元数据正确。"""
        service = self.make_service()
        first = await self.create_task(service, suffix="list_a")
        second = await self.create_task(service, suffix="list_b", target=BACKUP_TARGET_MINIO)
        third = await self.create_task(service, suffix="list_c", status=BACKUP_TASK_STATUS_DISABLED)

        page = await service.page(page=1, size=10, name=self.slug("list"))
        by_status = await service.page(page=1, size=10, name=self.slug("list"), status=BACKUP_TASK_STATUS_DISABLED)
        by_target = await service.page(page=1, size=10, name=self.slug("list"), target=BACKUP_TARGET_MINIO)
        page2 = await service.page(page=2, size=2, name=self.slug("list"))

        assert page.total == 3
        assert [item.id for item in page.list] == [int(third.id), int(second.id), int(first.id)]
        assert [item.id for item in by_status.list] == [int(third.id)]
        assert [item.id for item in by_target.list] == [int(second.id)]
        assert page2.total == 3 and len(page2.list) == 1 and page2.list[0].id == first.id

    async def test_page_without_filters_covers_filter_skip_branches(self) -> None:
        """不传任何筛选时 page_filtered 跳过全部条件分支。"""
        result = await self.make_service().page(page=1, size=1)

        assert result.page == 1 and result.size == 1 and len(result.list) <= 1

    async def test_soft_deleted_name_is_reusable(self) -> None:
        """软删任务不出现在列表 / 判重，且同名可再次创建。"""
        first = await self.create_task(suffix="reuse")
        await self.session.execute(
            update(SysBackupTask).where(SysBackupTask.id == int(first.id)).values(deleted_at=_FIXED_NOW)
        )
        await self.session.commit()
        service = self.make_service()

        page = await service.page(page=1, size=10, name=self.slug("reuse"))
        second = await self.create_task(service, suffix="reuse")

        assert all(item.id != int(first.id) for item in page.list)
        assert int(second.id) != int(first.id)


class TestTaskUpdate(_BackupServiceCase):
    """修改 / 启停：乐观锁 / 按需重算排期 / 改名判重 / 不存在。"""

    async def test_update_fields_and_next_run_rules(self) -> None:
        """改 cron 重算；仅改备注保持排期；停用清空；重新启用重算；版本递增。"""
        service = self.make_service()
        created = await self.create_task(service, suffix="upd")
        next_before = created.next_run_at

        updated = await service.update(
            int(created.id),
            BackupTaskUpdateRequest(
                name=self.slug("upd_new"),
                cron="30 4 * * *",
                target=BACKUP_TARGET_MINIO,
                retention_days=90,
                status=BACKUP_TASK_STATUS_ENABLED,
                remark="改备注",
                version=created.version,
            ),
        )
        remark_only = await service.update(
            int(created.id),
            BackupTaskUpdateRequest(remark="仅改备注", version=updated.version),
        )
        disabled = await service.update(
            int(created.id),
            BackupTaskUpdateRequest(status=BACKUP_TASK_STATUS_DISABLED, version=remark_only.version),
        )
        enabled = await service.update(
            int(created.id),
            BackupTaskUpdateRequest(status=BACKUP_TASK_STATUS_ENABLED, version=disabled.version),
        )

        assert updated.name == self.slug("upd_new")
        assert updated.cron == "30 4 * * *"
        assert updated.target == BACKUP_TARGET_MINIO
        assert updated.retention_days == 90
        assert updated.next_run_at == datetime(2026, 12, 26, 4, 30, 0)
        assert updated.version == created.version + 1
        assert remark_only.next_run_at == updated.next_run_at
        assert remark_only.remark == "仅改备注"
        assert disabled.next_run_at is None
        assert disabled.status == BACKUP_TASK_STATUS_DISABLED
        assert enabled.next_run_at == datetime(2026, 12, 26, 4, 30, 0)
        assert next_before != updated.next_run_at

    async def test_update_checked_false_raises_conflict(self) -> None:
        """条件 UPDATE 未命中（并发窗口）同样转 10004。"""
        service = self.make_service()
        created = await self.create_task(service, suffix="upd_race")

        with (
            patch.object(BackupTaskRepository, "update_checked", return_value=False),
            pytest.raises(ConcurrentConflictError) as exc,
        ):
            await service.update(int(created.id), BackupTaskUpdateRequest(remark="race", version=created.version))
        assert exc.value.code == 10004

    async def test_update_conflicts_and_missing(self) -> None:
        """版本不匹配 10004；不存在 10002；改名撞名 94001。"""
        service = self.make_service()
        first = await self.create_task(service, suffix="conf_a")
        second = await self.create_task(service, suffix="conf_b")

        with pytest.raises(ConcurrentConflictError) as stale:
            await service.update(int(first.id), BackupTaskUpdateRequest(version=first.version + 5))
        with pytest.raises(NotFoundError) as missing:
            await service.update(9000000000000000999, BackupTaskUpdateRequest(version=1))
        with pytest.raises(BackupTaskExistsError) as duplicate:
            await service.update(int(first.id), BackupTaskUpdateRequest(name=second.name, version=first.version))

        assert stale.value.code == 10004
        assert missing.value.code == 10002
        assert duplicate.value.code == 94001


class TestTaskTrigger(_BackupServiceCase):
    """手动触发：成功 / 停用 / 并发 / 幂等 / 限流 / 提交失败回滚。"""

    async def test_trigger_success_writes_log_updates_task_and_submits_job(self) -> None:
        """启用任务触发：running 记录、last_run_at、作业规格与锁 / 限流记录齐备。"""
        task = await self.create_task(suffix="run_ok")
        runner = _RecordingRunner()
        lock = _RecordingLock()
        idempotency = _IdempotencyProbe()
        limiter = _RecordingLimiter()
        service = self.make_service(runner=runner, lock=lock, idempotency=idempotency, limiter=limiter)

        result = await service.trigger(int(task.id), operator_id=1001, tenant_id="1001")

        assert result.task_id == int(task.id)
        assert result.log_id > 0 and result.job_id == 9000000000000000101
        assert len(runner.submissions) == 1
        submission = runner.submissions[0]
        assert submission.job_type == BACKUP_RUN_JOB_TYPE
        assert submission.idempotency_key == f"backup:job:{task.id}:{result.log_id}"
        assert submission.payload.get("task_id") == int(task.id)
        assert submission.payload.get("log_id") == result.log_id
        assert submission.payload.get("trigger_source") == BACKUP_TRIGGER_MANUAL
        assert submission.payload.get("idempotency_key") == f"backup:run:{task.id}:{result.log_id}"
        assert list(runner.tenant_ids) == [None]
        log = await BackupLogRepository(self.session).get(result.log_id)
        assert log is not None
        assert log.status == BACKUP_LOG_STATUS_RUNNING
        assert log.trigger_source == BACKUP_TRIGGER_MANUAL
        assert log.target == "db"
        assert log.started_at is None
        stored = await BackupTaskRepository(self.session).get(int(task.id))
        assert stored is not None and stored.last_run_at == _FIXED_NOW
        assert list(lock.acquired) == [backup_task_lock_key(int(task.id))]
        assert list(lock.released) == [backup_task_lock_key(int(task.id))]
        assert len(limiter.keys) == 1 and ":rate:user:1001" in limiter.keys[0]
        assert limiter.rules[0].limit == BACKUP_TRIGGER_RATE_LIMIT
        assert limiter.rules[0].window == BACKUP_TRIGGER_RATE_WINDOW
        assert list(idempotency.begun) == []

    async def test_trigger_disabled_task_allowed(self) -> None:
        """停用任务仍可手动触发（仅校验存在与并发）。"""
        task = await self.create_task(suffix="run_off", status=BACKUP_TASK_STATUS_DISABLED)
        service = self.make_service()

        result = await service.trigger(int(task.id))

        assert result.log_id > 0

    async def test_trigger_missing_task_releases_idempotency(self) -> None:
        """任务不存在 10002；幂等键占用被释放、锁被释放。"""
        lock = _RecordingLock()
        idempotency = _IdempotencyProbe()
        service = self.make_service(lock=lock, idempotency=idempotency)

        with pytest.raises(NotFoundError) as exc:
            await service.trigger(9000000000000000999, idempotency_key="missing", operator_id=1001)

        assert exc.value.code == 10002
        assert len(idempotency.released) == 1
        assert len(lock.released) == 1

    async def test_trigger_rejects_running_log(self) -> None:
        """已有同任务 running 记录 → 94002，不新建记录、不提交作业。"""
        task = await self.create_task(suffix="run_busy")
        await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        runner = _RecordingRunner()
        lock = _RecordingLock()
        service = self.make_service(runner=runner, lock=lock)

        with pytest.raises(BackupAlreadyRunningError) as exc:
            await service.trigger(int(task.id))

        assert exc.value.code == 94002
        assert len(runner.submissions) == 0
        assert await self.count_logs(int(task.id)) == 1
        assert len(lock.released) == 1

    async def test_trigger_lock_busy_and_unavailable(self) -> None:
        """短锁被占 94002；锁 Redis 不可用 10012；成功路径释放异常只告警。"""
        task = await self.create_task(suffix="run_lock")
        lock_key = backup_task_lock_key(int(task.id))
        busy_lock = _RecordingLock(busy=ConcurrentStableSet((lock_key,)))
        with pytest.raises(BackupAlreadyRunningError) as busy:
            await self.make_service(lock=busy_lock).trigger(int(task.id))
        assert busy.value.code == 94002

        broken_lock = _RecordingLock(acquire_error=OSError("redis down"))
        idempotency = _IdempotencyProbe()
        with pytest.raises(RedisUnavailableError) as unavailable:
            await self.make_service(lock=broken_lock, idempotency=idempotency).trigger(
                int(task.id), idempotency_key="lockerr", operator_id=1001
            )
        assert unavailable.value.code == 10012
        assert len(idempotency.released) == 1

        release_broken = _RecordingLock(release_error=OSError("release down"))
        result = await self.make_service(lock=release_broken).trigger(int(task.id))
        assert result.log_id > 0

    async def test_trigger_idempotency_replay_and_processing(self) -> None:
        """同键重复触发回放首次结果（不再限流 / 加锁 / 落记录）；处理中占位 94002。"""
        task = await self.create_task(suffix="run_idem")
        runner = _RecordingRunner()
        lock = _RecordingLock()
        idempotency = _IdempotencyProbe()
        limiter = _RecordingLimiter()
        service = self.make_service(runner=runner, lock=lock, idempotency=idempotency, limiter=limiter)

        first = await service.trigger(int(task.id), idempotency_key="key-1", operator_id=1001, tenant_id="1001")
        second = await service.trigger(int(task.id), idempotency_key="key-1", operator_id=1001, tenant_id="1001")

        assert second == first
        assert len(runner.submissions) == 1
        assert len(limiter.keys) == 1
        assert len(lock.acquired) == 1
        assert len(idempotency.saved) == 1
        saved_key = next(iter(idempotency.saved))
        assert saved_key.endswith(f"backup:run:{task.id}:key-1")

        processing = _IdempotencyProbe(begin_result=False, cached=None)
        with pytest.raises(BackupAlreadyRunningError) as exc:
            await self.make_service(idempotency=processing).trigger(int(task.id), idempotency_key="inflight")
        assert exc.value.code == 94002

        cached = ConcurrentStableDict({"task_id": int(task.id), "log_id": 991, "job_id": 992})
        replay = await self.make_service(idempotency=_IdempotencyProbe(begin_result=False, cached=cached)).trigger(
            int(task.id), idempotency_key="cached"
        )
        assert replay.task_id == int(task.id) and replay.log_id == 991 and replay.job_id == 992

    async def test_trigger_idempotency_failures_and_key_validation(self) -> None:
        """幂等键形态非法 10001；存储异常 10012；保存失败仅告警并释放占位；释放失败不掩盖原始异常。"""
        task = await self.create_task(suffix="run_idem_err")
        service = self.make_service()
        for bad in ("bad key!", "x" * 65):
            with pytest.raises(ParamError):
                await service.trigger(int(task.id), idempotency_key=bad)

        with pytest.raises(RedisUnavailableError) as begin_error:
            await self.make_service(idempotency=_IdempotencyProbe(begin_error=OSError("redis down"))).trigger(
                int(task.id), idempotency_key="begin-err"
            )
        assert begin_error.value.code == 10012

        with pytest.raises(RedisUnavailableError) as load_error:
            await self.make_service(
                idempotency=_IdempotencyProbe(begin_result=False, load_error=OSError("redis down"))
            ).trigger(int(task.id), idempotency_key="load-err")
        assert load_error.value.code == 10012

        save_task = await self.create_task(suffix="run_save_fail")
        save_failed = _IdempotencyProbe(save_error=OSError("save down"))
        result = await self.make_service(idempotency=save_failed).trigger(
            int(save_task.id), idempotency_key="save-fail", operator_id=1001
        )
        assert result.log_id > 0
        assert len(save_failed.released) == 1

        blank_task = await self.create_task(suffix="run_blank_key")
        blank = await self.make_service().trigger(int(blank_task.id), idempotency_key="   ")
        assert blank.log_id > 0

        deny_task = await self.create_task(suffix="run_release_err")
        deny_idempotency = _IdempotencyProbe(release_error=OSError("release down"))
        with pytest.raises(RateLimitError) as limited:
            await self.make_service(idempotency=deny_idempotency, limiter=_RecordingLimiter(allowed=False)).trigger(
                int(deny_task.id), idempotency_key="deny", operator_id=1001
            )
        assert limited.value.code == 10005

    async def test_trigger_rate_limit_denied_releases_idempotency(self) -> None:
        """限流拒绝 10005，幂等键占用释放，未获取分布式锁。"""
        task = await self.create_task(suffix="run_rate")
        lock = _RecordingLock()
        idempotency = _IdempotencyProbe()
        with pytest.raises(RateLimitError) as exc:
            await self.make_service(
                lock=lock, idempotency=idempotency, limiter=_RecordingLimiter(allowed=False)
            ).trigger(int(task.id), idempotency_key="rate-key", operator_id=1001)
        assert exc.value.code == 10005
        assert len(lock.acquired) == 0
        assert len(idempotency.released) == 1

    async def test_trigger_submit_failure_rolls_back_and_releases(self) -> None:
        """作业提交失败：记录与 last_run_at 回滚，锁与幂等键释放。"""
        task = await self.create_task(suffix="run_fail")
        runner = _RecordingRunner(submit_error=RuntimeError("job submit failed"))
        lock = _RecordingLock()
        idempotency = _IdempotencyProbe()
        service = self.make_service(runner=runner, lock=lock, idempotency=idempotency)

        with pytest.raises(RuntimeError):
            await service.trigger(int(task.id), idempotency_key="submit-fail", operator_id=1001)

        assert await self.count_logs(int(task.id)) == 0
        stored = await BackupTaskRepository(self.session).get(int(task.id))
        assert stored is not None and stored.last_run_at is None
        assert len(lock.released) == 1
        assert len(idempotency.released) == 1


class TestPlaceholderJob(_BackupServiceCase):
    """`platform.backup.run` 最小占位 handler。"""

    async def test_placeholder_marks_running_log_failed(self) -> None:
        """有 log_id 且记录 running：收敛 failed 并返回不可重试失败。"""
        task = await self.create_task(suffix="ph")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        ctx = JobContext(
            job_id=1,
            job_type=BACKUP_RUN_JOB_TYPE,
            service_key="platform",
            db_key="platform_platform",
            payload=ConcurrentStableDict({"log_id": int(log.id)}),
            open_session=lambda: _yield_session(self.session),
        )

        result = await BackupRunJob().run(ctx)

        assert isinstance(result, JobResult)
        assert result.status == "failed" and result.retryable is False
        assert result.message == BACKUP_PLACEHOLDER_MESSAGE
        assert result.output is not None and result.output.get("log_id") == int(log.id)
        fresh = await BackupLogRepository(self.session).get(int(log.id))
        assert fresh is not None
        assert fresh.status == BACKUP_LOG_STATUS_FAILED
        assert fresh.error_msg == BACKUP_PLACEHOLDER_MESSAGE
        assert fresh.finished_at is not None

    async def test_placeholder_missing_or_invalid_log_id(self) -> None:
        """缺 log_id / 非整数 log_id 不访问会话，返回不可重试失败。"""
        payloads: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict[str, object](),
                ConcurrentStableDict[str, object]({"log_id": "abc"}),
            )
        )
        for payload in payloads:
            ctx = JobContext(
                job_id=1,
                job_type=BACKUP_RUN_JOB_TYPE,
                service_key="platform",
                db_key="platform_platform",
                payload=payload,
                open_session=None,
            )

            result = await BackupRunJob().run(ctx)

            assert result.status == "failed" and result.retryable is False
            assert result.output is not None and "placeholder" in result.output

    async def test_placeholder_non_running_and_truncation(self) -> None:
        """记录不存在也返回失败；失败记录再次收敛返回 False；错误摘要按 512 截断。"""
        task = await self.create_task(suffix="ph2")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        ctx = JobContext(
            job_id=2,
            job_type=BACKUP_RUN_JOB_TYPE,
            service_key="platform",
            db_key="platform_platform",
            payload=ConcurrentStableDict({"log_id": 9000000000000000999}),
            open_session=lambda: _yield_session(self.session),
        )
        missing = await BackupRunJob().run(ctx)
        assert missing.status == "failed"

        repo = BackupLogRepository(self.session)
        updated = await repo.mark_placeholder_failed(int(log.id), message="x" * 600, now=_FIXED_NOW)
        await self.session.commit()
        assert updated is True
        again = await repo.mark_placeholder_failed(int(log.id), message="again", now=_FIXED_NOW)
        assert again is False
        fresh = await repo.get(int(log.id))
        assert fresh is not None and fresh.error_msg is not None and len(fresh.error_msg) == 512

    async def test_task_service_default_clock_and_settings(self) -> None:
        """未注入时钟 / 配置源时取当前 UTC 与 `[backup]` 默认保留期。"""
        service = BackupTaskService(
            BackupTaskRepository(self.session),
            BackupLogRepository(self.session),
            self.uow,
            runner=cast("JobRunner", _RecordingRunner()),
            lock=_RecordingLock(),
            idempotency=_IdempotencyProbe(),
            limiter=_RecordingLimiter(),
        )
        item = await service.create(BackupTaskCreateRequest(name=self.slug("default_clock"), cron="0 3 * * *"))
        self._task_ids.add(int(item.id))

        assert item.retention_days == 30
        assert item.next_run_at is not None
