"""备份执行记录查询与恢复演练登记接口（05_03；Kiwi 3651）。

覆盖口径：
- 未认证 401；无 `backup:query` / `backup:manage` 的登录主体 403 + 30001；
- `GET /api/v1/backup/logs` 分页 / 筛选 / 固定主键倒序 / 字段含 `task_name` / 空结果；
- `POST /api/v1/backup/logs/{log_id}/restore-verify` 成功返回完整条目、非成功与不存在 `94005 / 409`、
  重复登记更新时间与版本、非法幂等键 `10001`、同幂等键结果回放；
- 用例自造任务 / 记录在收尾硬删，不污染共享平台库。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import delete, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SUCCESS,
    BACKUP_TASK_STATUS_ENABLED,
    BACKUP_TRIGGER_SCHEDULE,
    SysBackupLog,
    SysBackupTask,
)
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from tests_support.auth import auth_headers
from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3651)

_LOGS_API = "/api/v1/backup/logs"


class _LogApiCase(PlatformSessionCase):
    """系统档用例公共构造：自造任务 / 记录并收尾清理。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._log_ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """硬删自造记录与任务。"""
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

    async def create_task(self, suffix: str = "api") -> SysBackupTask:
        """直接落一条启用任务并登记清理。"""
        task = SysBackupTask(
            name=self.slug(suffix),
            cron="0 3 * * *",
            target="db",
            retention_days=30,
            status=BACKUP_TASK_STATUS_ENABLED,
            next_run_at=datetime(2026, 12, 26, 3, 0, 0),
            last_run_at=None,
        )
        stored = await BackupTaskRepository(self.session).add(task)
        await self.session.commit()
        self._task_ids.add(int(stored.id))
        return stored

    async def create_log(
        self,
        task_id: int,
        *,
        status: str = BACKUP_LOG_STATUS_SUCCESS,
        target: str = "db",
        started_at: datetime | None = None,
        file_key: str | None = None,
    ) -> SysBackupLog:
        """直接落一条执行记录并登记清理。"""
        log = SysBackupLog(
            task_id=task_id,
            target=target,
            trigger_source=BACKUP_TRIGGER_SCHEDULE,
            status=status,
            started_at=started_at,
            file_key=file_key,
            size=1024 if file_key else None,
            cost_time=100 if file_key else None,
        )
        stored = await BackupLogRepository(self.session).add(log)
        await self.session.commit()
        self._log_ids.add(int(stored.id))
        return stored

    async def reload_log(self, log_id: int) -> SysBackupLog | None:
        """按主键重取记录（清缓存后）。"""
        result = await self.session.execute(
            select(SysBackupLog).where(SysBackupLog.id == log_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()


class TestBackupLogAuth(_LogApiCase):
    """认证与权限码。"""

    async def test_unauthorized(self) -> None:
        """无凭证访问列表与登记：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            listed = await client.get(_LOGS_API)
            verified = await client.post(f"{_LOGS_API}/1/restore-verify")

        assert listed.status_code == 401
        assert verified.status_code == 401

    async def test_forbidden_without_permission(self) -> None:
        """无对应权限码的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            listed = await client.get(_LOGS_API)
            verified = await client.post(f"{_LOGS_API}/1/restore-verify")

        for response in (listed, verified):
            assert response.status_code == 403
            assert response.json()["code"] == 30001


class TestBackupLogQueryApi(_LogApiCase):
    """执行记录分页查询。"""

    async def test_list_filters_order_and_fields(self) -> None:
        """分页 / 筛选 / 固定主键倒序 / 字段齐全含 task_name / 空结果。"""
        task = await self.create_task("logs")
        first = await self.create_log(
            int(task.id),
            target="db",
            started_at=datetime(2026, 12, 25, 8, 0, 0),
            file_key="bms:global:backups:1/1.tar.gz",
        )
        second = await self.create_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)
        third = await self.create_log(
            int(task.id),
            target="minio",
            started_at=datetime(2026, 12, 25, 9, 0, 0),
            file_key="bms:global:backups:1/3.tar.gz",
        )

        response = await self.http.get(_LOGS_API, params={"page": 1, "size": 2, "task_id": int(task.id)})
        body = response.json()
        assert response.status_code == 200 and body["code"] == 0, body
        data: ConcurrentStableDict[str, Any] = ConcurrentStableDict(body["data"])
        assert data["total"] == 3 and data["page"] == 1 and data["size"] == 2
        items = data["list"]
        assert [item["id"] for item in items] == [str(int(third.id)), str(int(second.id))]
        assert set(items[0]) == {
            "id",
            "task_id",
            "task_name",
            "target",
            "trigger_source",
            "status",
            "file_key",
            "size",
            "cost_time",
            "started_at",
            "finished_at",
            "error_msg",
            "retention_until",
            "disposed_at",
            "restore_verified_at",
            "created_at",
            "updated_at",
            "version",
        }
        assert items[0]["task_name"] == task.name
        assert items[0]["file_key"] == "bms:global:backups:1/3.tar.gz"
        assert items[1]["status"] == BACKUP_LOG_STATUS_RUNNING

        filtered = await self.http.get(
            _LOGS_API,
            params={
                "task_id": int(task.id),
                "target": "db",
                "status": BACKUP_LOG_STATUS_SUCCESS,
                "started_from": "2026-12-25T08:00:00",
                "started_to": "2026-12-25T08:00:00",
            },
        )
        filtered_data = filtered.json()["data"]
        assert filtered_data["total"] == 1
        assert filtered_data["list"][0]["id"] == str(int(first.id))

        empty = await self.http.get(_LOGS_API, params={"task_id": int(task.id), "target": "tape"})
        assert empty.json()["data"] == {"list": [], "total": 0, "page": 1, "size": 20}


class TestBackupRestoreVerifyApi(_LogApiCase):
    """恢复演练登记。"""

    async def test_verify_success_repeat_and_idempotency(self) -> None:
        """成功登记返回完整条目；同键回放首次结果；不带键重复登记推进版本与时间。"""
        task = await self.create_task("verify")
        log = await self.create_log(int(task.id), file_key="bms:global:backups:1/9.tar.gz")
        headers: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"Idempotency-Key": "verify-key"})

        first = await self.http.post(f"{_LOGS_API}/{int(log.id)}/restore-verify", headers=headers)
        first_body = first.json()
        assert first.status_code == 200 and first_body["code"] == 0, first_body
        first_data = first_body["data"]
        assert first_data["id"] == str(int(log.id))
        assert first_data["task_name"] == task.name
        assert first_data["restore_verified_at"] is not None
        stored = await self.reload_log(int(log.id))
        assert stored is not None and stored.restore_verified_at is not None
        first_version = stored.version
        first_verified = stored.restore_verified_at

        replay = await self.http.post(f"{_LOGS_API}/{int(log.id)}/restore-verify", headers=headers)
        assert replay.status_code == 200
        assert replay.json()["data"] == first_data
        after_replay = await self.reload_log(int(log.id))
        assert after_replay is not None and after_replay.version == first_version

        repeated = await self.http.post(f"{_LOGS_API}/{int(log.id)}/restore-verify")
        repeated_body = repeated.json()
        assert repeated.status_code == 200 and repeated_body["code"] == 0, repeated_body
        assert repeated_body["data"]["restore_verified_at"] is not None
        after_repeat = await self.reload_log(int(log.id))
        assert after_repeat is not None
        assert after_repeat.version == first_version + 1
        assert after_repeat.restore_verified_at is not None
        assert after_repeat.restore_verified_at >= first_verified

    async def test_verify_errors_94005_and_invalid_key(self) -> None:
        """非成功 / 不存在 94005 / 409；非法幂等键 10001 / 200。"""
        task = await self.create_task("verify_err")
        running = await self.create_log(int(task.id), status=BACKUP_LOG_STATUS_RUNNING)

        not_success = await self.http.post(f"{_LOGS_API}/{int(running.id)}/restore-verify")
        missing = await self.http.post(f"{_LOGS_API}/9000000000000000999/restore-verify")
        assert not_success.status_code == 409 and not_success.json()["code"] == 94005
        assert missing.status_code == 409 and missing.json()["code"] == 94005

        bad_key = await self.http.post(
            f"{_LOGS_API}/{int(running.id)}/restore-verify",
            headers=ConcurrentStableFrozenDict({"Idempotency-Key": "bad key!"}),
        )
        assert bad_key.status_code == 200 and bad_key.json()["code"] == 10001
