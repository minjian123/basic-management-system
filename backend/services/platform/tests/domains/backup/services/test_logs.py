"""备份记录查询与恢复演练登记服务（05_03；Kiwi 3651）。

覆盖口径：
- 分页查询：`id DESC`、主键 / 目标 / 状态 / 开始时间闭区间筛选、非法筛选空集、空 `started_at` 不命中、
  任务名批量补取（任务已软删为空）、空页返回；
- 恢复演练登记：仅成功记录（其余与不存在 / 已软删统一 94005）、条件更新竞态 94005、重复登记更新为最新
  验证时刻、默认时钟、任务名补取；
- 幂等：非法键 10001、空白视为未携带、同键结果回放（不触库）、处理中 10004、存储异常 10012、
  保存失败只告警并释放、业务失败释放占位、释放异常不掩盖结果；
- 仓储：任务名批量取（空清单 / 混合状态）、启用判定、兜底启用（含不存在返回 False）。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from unittest.mock import patch

import pytest
from sqlalchemy import delete, select, update

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    BackupRestoreVerifyInvalidError,
    ConcurrentConflictError,
    ParamError,
    RedisUnavailableError,
)
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore, build_idempotency_key
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SKIPPED,
    BACKUP_LOG_STATUS_SUCCESS,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_MANUAL,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupLogItem
from bms_platform.domains.backup.services.logs import BACKUP_RESTORE_IDEMPOTENCY_TTL, BackupLogService
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3651)

_FIXED_NOW = datetime(2026, 12, 25, 10, 0, 0)
"""固定基准时刻（UTC naive）。"""

_LATER = datetime(2026, 12, 25, 11, 30, 0)
"""较晚基准时刻（UTC naive，测重复登记更新）。"""


class _IdempotencyProbe(IdempotencyStore):
    """幂等存储替身：内存自动去重、可配置固定返回 / 缓存 / 故障注入。"""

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
        """首次占用（固定返回 / 抛错 / 内存去重）。"""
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
        """取首次结果（固定缓存 / 抛错 / 内存读取）。"""
        if self._load_error is not None:
            raise self._load_error
        if self._cached is not None:
            return dict(self._cached)
        value = self._store.get(key)
        if value is None:
            return None
        return dict(cast("Mapping[str, object]", value))

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 86400) -> None:
        """保存首次结果（抛错 / 内存保存）。"""
        del ttl
        if self._save_error is not None:
            raise self._save_error
        stored: ConcurrentStableDict[str, object] = ConcurrentStableDict(payload)
        self.saved.set(key, stored)
        self._store.set(key, stored)

    async def release(self, key: str) -> None:
        """释放幂等键（抛错 / 内存删除）。"""
        if self._release_error is not None:
            raise self._release_error
        self.released.add(key)
        if key in self._store:
            self._store.get_and_remove(key)


class _LogCase(PlatformDbCase):
    """服务用例公共构造：平台库会话 + 自造任务 / 记录收尾清理。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._log_ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """硬删自造记录与任务（避免污染共享平台库）。"""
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

    async def seed_task(
        self,
        suffix: str,
        *,
        status: str = BACKUP_TASK_STATUS_ENABLED,
        deleted: bool = False,
    ) -> SysBackupTask:
        """直接落一条任务并登记清理。"""
        task = SysBackupTask(
            name=self.slug(suffix),
            cron="0 3 * * *",
            target="db",
            retention_days=30,
            status=status,
            next_run_at=None,
            last_run_at=None,
        )
        if deleted:
            task.deleted_at = _FIXED_NOW
        session = self.session
        stored = await BackupTaskRepository(session).add(task)
        await self.session.commit()
        self._task_ids.add(int(stored.id))
        return stored

    async def seed_log(
        self,
        task_id: int,
        *,
        target: str = "db",
        trigger_source: str = BACKUP_TRIGGER_SCHEDULE,
        status: str = BACKUP_LOG_STATUS_SUCCESS,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        error_msg: str | None = None,
        file_key: str | None = None,
        size: int | None = None,
        cost_time: int | None = None,
        retention_until: datetime | None = None,
        deleted: bool = False,
    ) -> SysBackupLog:
        """直接落一条执行记录并登记清理。"""
        log = SysBackupLog(
            task_id=task_id,
            target=target,
            trigger_source=trigger_source,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            error_msg=error_msg,
            file_key=file_key,
            size=size,
            cost_time=cost_time,
            retention_until=retention_until,
        )
        if deleted:
            log.deleted_at = _FIXED_NOW
        session = self.session
        stored = await BackupLogRepository(session).add(log)
        await self.session.commit()
        self._log_ids.add(int(stored.id))
        return stored

    def make_service(
        self,
        *,
        idempotency: _IdempotencyProbe | None = None,
        clock_now: datetime | None = _FIXED_NOW,
    ) -> BackupLogService:
        """构造服务（缺省固定时钟与空幂等替身）。"""
        session = self.session
        return BackupLogService(
            BackupLogRepository(session),
            BackupTaskRepository(session),
            self.uow,
            idempotency=idempotency if idempotency is not None else _IdempotencyProbe(),
            clock=None if clock_now is None else (lambda: clock_now),
        )


class TestLogPage(_LogCase):
    """执行记录分页查询：排序 / 筛选 / 任务名 / 空页。"""

    async def test_default_order_and_task_name(self) -> None:
        """固定主键倒序；返回字段齐全；任务软删后 task_name 为空。"""
        task = await self.seed_task("page")
        first = await self.seed_log(
            int(task.id),
            started_at=datetime(2026, 12, 25, 8, 0, 0),
            finished_at=datetime(2026, 12, 25, 8, 5, 0),
            file_key="bms:global:backups:1/2.tar.gz",
            size=4096,
            cost_time=300000,
            retention_until=datetime(2027, 1, 24, 8, 5, 0),
        )
        second = await self.seed_log(
            int(task.id),
            target="minio",
            trigger_source=BACKUP_TRIGGER_MANUAL,
            status=BACKUP_LOG_STATUS_RUNNING,
        )
        deleted_log = await self.seed_log(
            int(task.id), status=BACKUP_LOG_STATUS_FAILED, error_msg="脱敏摘要", deleted=True
        )

        page = await self.make_service().page(page=1, size=10, task_id=int(task.id))

        assert page.total == 2
        assert [int(item.id) for item in page.list] == [int(second.id), int(first.id)]
        assert int(deleted_log.id) not in [int(item.id) for item in page.list]
        first_item = page.list[1]
        assert first_item.task_id == int(task.id)
        assert first_item.task_name == task.name
        assert first_item.target == "db"
        assert first_item.trigger_source == BACKUP_TRIGGER_SCHEDULE
        assert first_item.status == BACKUP_LOG_STATUS_SUCCESS
        assert first_item.file_key == "bms:global:backups:1/2.tar.gz"
        assert first_item.size == 4096
        assert first_item.cost_time == 300000
        assert first_item.started_at == datetime(2026, 12, 25, 8, 0, 0)
        assert first_item.finished_at == datetime(2026, 12, 25, 8, 5, 0)
        assert first_item.retention_until == datetime(2027, 1, 24, 8, 5, 0)
        assert first_item.restore_verified_at is None and first_item.disposed_at is None
        assert first_item.version == first.version
        assert page.model_dump(mode="json")["list"][0]["id"] == str(int(second.id))

        await self.session.execute(
            update(SysBackupTask).where(SysBackupTask.id == int(task.id)).values(deleted_at=_FIXED_NOW)
        )
        await self.session.commit()
        after_delete = await self.make_service().page(page=1, size=10, task_id=int(task.id))
        assert [item.task_name for item in after_delete.list] == [None, None]

    async def test_filters_and_empty_page(self) -> None:
        """任务 / 目标 / 状态 / 开始时间闭区间筛选；非法值空集；空页返回空列表。"""
        task = await self.seed_task("filters")
        other = await self.seed_task("filters_other")
        early = await self.seed_log(
            int(task.id), target="db", status=BACKUP_LOG_STATUS_SUCCESS, started_at=datetime(2026, 12, 25, 8, 0, 0)
        )
        middle = await self.seed_log(
            int(task.id), target="minio", status=BACKUP_LOG_STATUS_FAILED, started_at=datetime(2026, 12, 25, 9, 0, 0)
        )
        late = await self.seed_log(
            int(task.id), target="db", status=BACKUP_LOG_STATUS_SKIPPED, started_at=datetime(2026, 12, 25, 10, 0, 0)
        )
        no_start = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        other_log = await self.seed_log(
            int(other.id), status=BACKUP_LOG_STATUS_SUCCESS, started_at=datetime(2026, 12, 25, 9, 30, 0)
        )
        service = self.make_service()

        by_task = await service.page(page=1, size=10, task_id=int(task.id))
        assert by_task.total == 4
        assert {int(item.id) for item in by_task.list} == {
            int(early.id),
            int(middle.id),
            int(late.id),
            int(no_start.id),
        }

        by_target = await service.page(page=1, size=10, task_id=int(task.id), target="minio")
        assert [int(item.id) for item in by_target.list] == [int(middle.id)]

        by_status = await service.page(page=1, size=10, task_id=int(task.id), status=BACKUP_LOG_STATUS_SKIPPED)
        assert [int(item.id) for item in by_status.list] == [int(late.id)]

        by_range = await service.page(
            page=1,
            size=10,
            task_id=int(task.id),
            started_from=datetime(2026, 12, 25, 8, 0, 0),
            started_to=datetime(2026, 12, 25, 9, 0, 0),
        )
        assert [int(item.id) for item in by_range.list] == [int(middle.id), int(early.id)]
        assert int(no_start.id) not in [int(item.id) for item in by_range.list]

        only_from = await service.page(
            page=1, size=10, task_id=int(task.id), started_from=datetime(2026, 12, 25, 9, 30, 0)
        )
        assert [int(item.id) for item in only_from.list] == [int(late.id)]

        only_to = await service.page(page=1, size=10, task_id=int(task.id), started_to=datetime(2026, 12, 25, 8, 0, 0))
        assert [int(item.id) for item in only_to.list] == [int(early.id)]

        invalid = await service.page(page=1, size=10, task_id=int(task.id), target="tape", status="paused")
        assert invalid.total == 0 and list(invalid.list) == []

        inverted = await service.page(
            page=1,
            size=10,
            task_id=int(task.id),
            started_from=datetime(2026, 12, 25, 11, 0, 0),
            started_to=datetime(2026, 12, 25, 9, 0, 0),
        )
        assert inverted.total == 0 and list(inverted.list) == []

        empty = await service.page(page=1, size=10, task_id=9000000000000000999)
        assert empty.total == 0 and list(empty.list) == []

        unfiltered = await service.page(page=1, size=100)
        unfiltered_ids = {int(item.id) for item in unfiltered.list}
        assert {int(early.id), int(middle.id), int(late.id), int(no_start.id), int(other_log.id)} <= unfiltered_ids
        assert other_log.id != 0


class TestRestoreVerify(_LogCase):
    """恢复演练登记：成功 / 拒绝 / 重复更新 / 竞态 / 默认时钟。"""

    async def test_success_and_repeat_updates_latest(self) -> None:
        """成功记录登记写入验证时间与版本递增；重复登记更新为最新时刻并返回完整条目。"""
        task = await self.seed_task("verify")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS, file_key="k")
        task_id, task_name = int(task.id), task.name
        log_id, initial_version = int(log.id), int(log.version)
        service = self.make_service(clock_now=_FIXED_NOW)

        first = await service.restore_verify(log_id)

        assert first.id == log_id
        assert first.task_id == task_id
        assert first.task_name == task_name
        assert first.restore_verified_at == _FIXED_NOW
        assert first.version == initial_version + 1
        stored = await BackupLogRepository(self.session).get(log_id)
        assert stored is not None
        assert stored.restore_verified_at == _FIXED_NOW
        assert stored.version == initial_version + 1
        await self.session.rollback()

        second = await self.make_service(clock_now=_LATER).restore_verify(log_id)

        assert second.restore_verified_at == _LATER
        assert second.version == initial_version + 2
        again = await BackupLogRepository(self.session).get(log_id)
        assert again is not None and again.restore_verified_at == _LATER

    async def test_rejects_missing_non_success_and_deleted(self) -> None:
        """不存在 / 已软删 / 非成功状态统一 94005（不写验证时间）。"""
        task = await self.seed_task("verify_reject")
        log_ids: ConcurrentStableList[int] = ConcurrentStableList()
        initial_versions: ConcurrentStableDict[int, int] = ConcurrentStableDict()
        for status in (
            BACKUP_LOG_STATUS_RUNNING,
            BACKUP_LOG_STATUS_FAILED,
            BACKUP_LOG_STATUS_SKIPPED,
        ):
            log = await self.seed_log(int(task.id), status=status)
            log_id = int(log.id)
            log_ids.add(log_id)
            initial_versions.set(log_id, int(log.version))
        deleted = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS, deleted=True)
        deleted_id = int(deleted.id)
        service = self.make_service()

        target_ids: ConcurrentStableList[int] = ConcurrentStableList(log_ids)
        target_ids.add(deleted_id)
        target_ids.add(9000000000000000999)
        for target_id in target_ids:
            with pytest.raises(BackupRestoreVerifyInvalidError) as exc_info:
                await service.restore_verify(target_id)
            assert int(exc_info.value.code) == 94005
            assert exc_info.value.http_status == 409

        first_id = log_ids[0]
        stored = await BackupLogRepository(self.session).get(first_id)
        assert stored is not None and stored.restore_verified_at is None
        assert stored.version == initial_versions.get(first_id)

    async def test_conditional_update_race_returns_94005(self) -> None:
        """条件更新未命中（并发状态变化 / 已删）抛 94005 回滚。"""
        task = await self.seed_task("verify_race")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)
        log_id = int(log.id)
        service = self.make_service()

        with (
            patch.object(BackupLogRepository, "mark_restore_verified", return_value=False),
            pytest.raises(BackupRestoreVerifyInvalidError) as exc_info,
        ):
            await service.restore_verify(log_id)

        assert int(exc_info.value.code) == 94005
        stored = await BackupLogRepository(self.session).get(log_id)
        assert stored is not None and stored.restore_verified_at is None

    async def test_default_clock_used_when_not_injected(self) -> None:
        """未注入时钟时使用当前 UTC naive 时刻。"""
        task = await self.seed_task("verify_clock")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)

        item = await self.make_service(clock_now=None).restore_verify(int(log.id))

        assert item.restore_verified_at is not None
        assert item.restore_verified_at.tzinfo is None
        assert item.restore_verified_at >= datetime(2026, 12, 25, 0, 0, 0)


class TestRestoreVerifyIdempotency(_LogCase):
    """恢复演练登记幂等键分支。"""

    async def test_invalid_key_and_blank_key(self) -> None:
        """非法幂等键 10001；空白视为未携带（不进幂等存储）。"""
        task = await self.seed_task("idem_key")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)
        probe = _IdempotencyProbe()
        service = self.make_service(idempotency=probe)

        for bad in ("bad key!", "x" * 65):
            with pytest.raises(ParamError) as exc_info:
                await service.restore_verify(int(log.id), idempotency_key=bad)
            assert int(exc_info.value.code) == 10001

        item = await service.restore_verify(int(log.id), idempotency_key="   ")

        assert item.restore_verified_at == _FIXED_NOW
        assert list(probe.begun) == [] and list(probe.saved) == []

    async def test_same_key_replays_cached_result(self) -> None:
        """同幂等键首次登记保存结果；重复请求直接回放缓存（不再触库）。"""
        task = await self.seed_task("idem_replay")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)
        log_id = int(log.id)
        probe = _IdempotencyProbe()
        service = self.make_service(idempotency=probe)
        expected_key = build_idempotency_key(key=f"backup:restore:{log_id}:verify-1", tenant=None)

        first = await service.restore_verify(log_id, idempotency_key=" verify-1 ")

        assert first.restore_verified_at == _FIXED_NOW
        assert list(probe.begun) == [expected_key]
        assert expected_key in probe.saved
        assert BACKUP_RESTORE_IDEMPOTENCY_TTL == 86400

        with patch.object(BackupLogRepository, "get", side_effect=AssertionError("回放不应触库")):
            replay = await self.make_service(idempotency=probe, clock_now=_LATER).restore_verify(
                log_id, idempotency_key="verify-1"
            )
        assert replay.id == first.id
        assert replay.restore_verified_at == _FIXED_NOW

    async def test_processing_conflict_and_storage_unavailable(self) -> None:
        """占位被占且无缓存：10004；begin / load 异常：10012。"""
        task = await self.seed_task("idem_err")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)

        with pytest.raises(ConcurrentConflictError) as conflict:
            await self.make_service(idempotency=_IdempotencyProbe(begin_result=False)).restore_verify(
                int(log.id), idempotency_key="busy"
            )
        assert int(conflict.value.code) == 10004
        assert conflict.value.http_status == 409

        with pytest.raises(RedisUnavailableError) as begin_err:
            await self.make_service(idempotency=_IdempotencyProbe(begin_error=RuntimeError("down"))).restore_verify(
                int(log.id), idempotency_key="begin_down"
            )
        assert int(begin_err.value.code) == 10012
        assert begin_err.value.http_status == 503

        with pytest.raises(RedisUnavailableError) as load_err:
            await self.make_service(
                idempotency=_IdempotencyProbe(begin_result=False, load_error=RuntimeError("down"))
            ).restore_verify(int(log.id), idempotency_key="load_down")
        assert int(load_err.value.code) == 10012

    async def test_business_failure_releases_claim(self) -> None:
        """业务失败（94005）时释放幂等占位，允许同键重试。"""
        task = await self.seed_task("idem_fail")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        probe = _IdempotencyProbe()
        expected_key = build_idempotency_key(key=f"backup:restore:{int(log.id)}:retry", tenant=None)

        with pytest.raises(BackupRestoreVerifyInvalidError):
            await self.make_service(idempotency=probe).restore_verify(int(log.id), idempotency_key="retry")

        assert list(probe.begun) == [expected_key]
        assert list(probe.released) == [expected_key]
        assert expected_key not in probe.saved

    async def test_save_failure_warns_and_releases(self) -> None:
        """保存幂等结果失败：业务已提交仍返回成功，释放占位只告警。"""
        task = await self.seed_task("idem_save")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)
        probe = _IdempotencyProbe(save_error=RuntimeError("save down"))

        item = await self.make_service(idempotency=probe).restore_verify(int(log.id), idempotency_key="save_fail")

        assert item.restore_verified_at == _FIXED_NOW
        assert int(item.id) == int(log.id)
        expected_key = build_idempotency_key(key=f"backup:restore:{int(log.id)}:save_fail", tenant=None)
        assert list(probe.released) == [expected_key]

        log2 = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_SUCCESS)
        probe_dual = _IdempotencyProbe(save_error=RuntimeError("save down"), release_error=RuntimeError("release down"))
        item2 = await self.make_service(idempotency=probe_dual).restore_verify(int(log2.id), idempotency_key="dual")
        assert item2.restore_verified_at == _FIXED_NOW
        assert list(probe_dual.released) == []


class TestBackupRepositoryAux(_LogCase):
    """仓储辅助：批量任务名、启用判定与兜底启用。"""

    async def test_names_by_ids_and_has_enabled_and_enable_due(self) -> None:
        """批量取名称跳过软删；has_enabled 看启用未删；enable_due 置启用与到期。"""
        disabled = await self.seed_task("aux_disabled", status=BACKUP_TASK_STATUS_DISABLED)
        disabled_id, disabled_name, initial_version = int(disabled.id), disabled.name, int(disabled.version)
        deleted = await self.seed_task("aux_deleted", status=BACKUP_TASK_STATUS_ENABLED, deleted=True)
        deleted_id = int(deleted.id)
        repo = BackupTaskRepository(self.session)

        assert await repo.names_by_ids(ConcurrentStableList()) == ConcurrentStableDict()
        names = await repo.names_by_ids(ConcurrentStableList((disabled_id, deleted_id)))
        assert dict(names) == {disabled_id: disabled_name}

        assert await repo.enable_due(disabled_id, now=_FIXED_NOW) is True
        assert await repo.enable_due(9000000000000000999, now=_FIXED_NOW) is False
        refreshed = await repo.get(disabled_id)
        assert refreshed is not None
        assert refreshed.status == BACKUP_TASK_STATUS_ENABLED
        assert refreshed.next_run_at == _FIXED_NOW
        assert refreshed.version == initial_version + 1
        assert await repo.has_enabled() is True
        await self.session.commit()

        stored = await BackupLogRepository(self.session).get(9000000000000000999)
        assert stored is None


class TestBackupLogItemSchema(_LogCase):
    """条目 schema 的基本契约。"""

    async def test_item_fields_and_optional_defaults(self) -> None:
        """ORM 最小字段可组装条目，可选字段默认空。"""
        task = await self.seed_task("schema")
        log = await self.seed_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        session: DbSession = self.session
        result = await session.execute(select(SysBackupLog).where(SysBackupLog.id == int(log.id)))
        row = result.scalar_one()

        item = BackupLogItem.model_validate(row)

        assert item.task_name is None
        assert item.file_key is None and item.size is None and item.cost_time is None
        assert item.started_at is None and item.finished_at is None and item.error_msg is None
        assert item.retention_until is None and item.disposed_at is None and item.restore_verified_at is None
        assert item.id == int(log.id)
