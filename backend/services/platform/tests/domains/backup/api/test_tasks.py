"""备份任务配置与手动触发接口（Kiwi 3648）：系统档 HTTP 鉴权 / 权限 / 列表 / 校验 / 触发。

覆盖口径：
- 未认证 401；无 `backup:query` / `backup:manage` / `backup:trigger` 的普通登录主体 403 + 30001；
- `GET /tasks` 返回字段与筛选；`POST` / `PUT` 校验错误码（10001 / 70002 / 94001 / 10002 / 10004）与启停；
- `POST /tasks/{id}/run` 非法幂等键 10001、不存在 10002、成功写 running 记录并提交 `platform.backup.run` 作业、
  重复触发因执行中 94002；
- 内部派发端点无服务令牌 401，服务令牌调用返回汇总（派发逻辑在服务用例覆盖）；
- 用例自造任务 / 记录 / 作业在收尾清理，不污染共享平台库。
"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import delete, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.models.job import SysJob
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_TASK_STATUS_DISABLED,
    BACKUP_TRIGGER_MANUAL,
    SysBackupLog,
    SysBackupTask,
)
from tests_support.auth import auth_headers
from tests_support.cases import PlatformSessionCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3648)

_TASKS_API = "/api/v1/backup/tasks"
_DISPATCH_API = "/api/v1/platform/internal/backups/dispatch"


def _run_path(task_id: int | str) -> str:
    """手动触发路径。"""
    return f"{_TASKS_API}/{task_id}/run"


class _BackupApiCase(PlatformSessionCase):
    """系统档用例公共构造：记录自造任务 / 记录 / 作业并收尾清理。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._task_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._log_ids: ConcurrentStableList[int] = ConcurrentStableList()
        self._job_ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """硬删自造任务 / 执行记录 / 作业。"""
        try:
            if self._task_ids:
                await self.session.execute(delete(SysBackupLog).where(SysBackupLog.task_id.in_(tuple(self._task_ids))))
                await self.session.execute(delete(SysBackupTask).where(SysBackupTask.id.in_(tuple(self._task_ids))))
            if self._job_ids:
                await self.session.execute(delete(SysJob).where(SysJob.id.in_(tuple(self._job_ids))))
            await self.session.commit()
        finally:
            await super().cleanup_layer()

    async def create_task(self, **overrides: object) -> ConcurrentStableDict[str, Any]:
        """经 HTTP 新增任务并登记收尾清理。"""
        payload: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {
                "name": self.slug("api"),
                "cron": "0 3 * * *",
                "target": "db",
                "status": "enabled",
            }
        )
        for key, value in overrides.items():
            payload.set(key, value)
        response = await self.http.post(_TASKS_API, json=dict(payload))
        body = response.json()
        assert body["code"] == 0, body
        data: ConcurrentStableDict[str, Any] = ConcurrentStableDict(body["data"])
        self._task_ids.add(int(data["id"]))
        return data

    async def job_by_id(self, job_id: int) -> SysJob | None:
        """按主键取作业记录。"""
        result = await self.session.execute(select(SysJob).where(SysJob.id == job_id))
        return result.scalar_one_or_none()

    async def log_by_id(self, log_id: int) -> SysBackupLog | None:
        """按主键取执行记录。"""
        result = await self.session.execute(select(SysBackupLog).where(SysBackupLog.id == log_id))
        return result.scalar_one_or_none()


class TestBackupTaskAuth(_BackupApiCase):
    """认证与权限码。"""

    async def test_unauthorized(self) -> None:
        """无凭证访问各端点：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            get_resp = await client.get(_TASKS_API)
            post_resp = await client.post(_TASKS_API, json={})
            put_resp = await client.put(f"{_TASKS_API}/1", json={"version": 1})
            run_resp = await client.post(_run_path(1))

        assert get_resp.status_code == 401
        assert post_resp.status_code == 401
        assert put_resp.status_code == 401
        assert run_resp.status_code == 401

    async def test_forbidden_without_permission(self) -> None:
        """无对应权限码的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            get_resp = await client.get(_TASKS_API)
            post_resp = await client.post(
                _TASKS_API,
                json={"name": self.slug("no_perm"), "cron": "0 3 * * *", "target": "db", "status": "enabled"},
            )
            put_resp = await client.put(f"{_TASKS_API}/1", json={"version": 1, "remark": "x"})
            run_resp = await client.post(_run_path(1))

        for response in (get_resp, post_resp, put_resp, run_resp):
            assert response.status_code == 403
            assert response.json()["code"] == 30001


class TestBackupTaskWriteApi(_BackupApiCase):
    """列表 / 新增 / 修改 / 启停与校验错误码。"""

    async def test_create_list_and_update_flow(self) -> None:
        """新增成功（默认保留期 / next_run_at）→ 筛选列表 → 修改 / 启停 → 乐观锁冲突。"""
        created = await self.create_task()
        assert set(created) == {
            "id",
            "name",
            "cron",
            "target",
            "retention_days",
            "status",
            "next_run_at",
            "last_run_at",
            "remark",
            "version",
            "created_at",
            "updated_at",
        }
        assert created["retention_days"] == 30
        assert created["next_run_at"] is not None
        assert created["last_run_at"] is None
        assert str(created["id"]) == created["id"]

        listed = await self.http.get(
            _TASKS_API,
            params={"page": 1, "size": 10, "name": self.slug("api"), "status": "enabled", "target": "db"},
        )
        list_data = listed.json()["data"]
        assert list_data["total"] == 1
        assert list_data["list"][0]["id"] == created["id"]

        updated = await self.http.put(
            f"{_TASKS_API}/{created['id']}",
            json={
                "cron": "30 4 * * *",
                "target": "minio",
                "retention_days": 90,
                "remark": "端点修改",
                "version": created["version"],
            },
        )
        update_data = updated.json()["data"]
        assert update_data["cron"] == "30 4 * * *"
        assert update_data["target"] == "minio"
        assert update_data["retention_days"] == 90
        assert update_data["version"] == created["version"] + 1

        disabled = await self.http.put(
            f"{_TASKS_API}/{created['id']}",
            json={"status": BACKUP_TASK_STATUS_DISABLED, "version": update_data["version"]},
        )
        disabled_data = disabled.json()["data"]
        assert disabled_data["status"] == BACKUP_TASK_STATUS_DISABLED
        assert disabled_data["next_run_at"] is None

        stale = await self.http.put(
            f"{_TASKS_API}/{created['id']}",
            json={"remark": "旧版本", "version": update_data["version"]},
        )
        missing = await self.http.put(
            f"{_TASKS_API}/9000000000000000999",
            json={"remark": "不存在", "version": 1},
        )
        assert stale.status_code == 409 and stale.json()["code"] == 10004
        assert missing.status_code == 404 and missing.json()["code"] == 10002

    async def test_create_validation_error_codes(self) -> None:
        """非法字段 10001（业务失败 HTTP 200）；cron 70002/400；重名 94001/409。"""
        duplicate_name = await self.create_task(name=self.slug("dup"), cron="0 3 * * *")
        assert duplicate_name["name"] == self.slug("dup")

        dup_resp = await self.http.post(
            _TASKS_API,
            json={"name": self.slug("dup"), "cron": "0 3 * * *", "target": "db", "status": "enabled"},
        )
        assert dup_resp.status_code == 409 and dup_resp.json()["code"] == 94001

        cron_resp = await self.http.post(
            _TASKS_API,
            json={"name": self.slug("bad_cron"), "cron": "bad", "target": "db", "status": "enabled"},
        )
        assert cron_resp.status_code == 400 and cron_resp.json()["code"] == 70002

        bad_payloads: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict({"name": "", "cron": "0 3 * * *", "target": "db", "status": "enabled"}),
                ConcurrentStableDict({"name": self.slug("bad_target"), "cron": "0 3 * * *", "target": "tape"}),
                ConcurrentStableDict({"name": self.slug("bad_ret"), "cron": "0 3 * * *", "retention_days": 0}),
                ConcurrentStableDict({"name": self.slug("bad_stat"), "cron": "0 3 * * *", "status": "paused"}),
                ConcurrentStableDict({"name": self.slug("bad_remark"), "cron": "0 3 * * *", "remark": "x" * 4001}),
            )
        )
        for payload in bad_payloads:
            resp = await self.http.post(_TASKS_API, json=dict(payload))
            assert resp.status_code == 200, resp.text
            assert resp.json()["code"] == 10001


class TestBackupTaskRunApi(_BackupApiCase):
    """手动触发与内部派发端点。"""

    async def test_run_success_writes_log_and_job_then_conflict(self) -> None:
        """成功触发落 running 记录并提交 `platform.backup.run`；重复触发因执行中 94002。"""
        task = await self.create_task()

        response = await self.http.post(_run_path(task["id"]))
        body = response.json()
        assert response.status_code == 200 and body["code"] == 0, body
        data = body["data"]
        assert data["task_id"] == task["id"]
        assert isinstance(data["log_id"], str) and isinstance(data["job_id"], str)
        log_id = int(data["log_id"])
        job_id = int(data["job_id"])
        self._log_ids.add(log_id)
        self._job_ids.add(job_id)

        log = await self.log_by_id(log_id)
        assert log is not None
        assert log.status == BACKUP_LOG_STATUS_RUNNING
        assert log.trigger_source == BACKUP_TRIGGER_MANUAL
        assert log.started_at is None
        assert log.target == "db"
        job = await self.job_by_id(job_id)
        assert job is not None
        assert job.job_type == "platform.backup.run"
        assert job.tenant_id is None
        assert str(int(task["id"])) in (job.payload or "")

        again = await self.http.post(_run_path(task["id"]))
        assert again.status_code == 409 and again.json()["code"] == 94002

    async def test_run_validation_and_missing_task(self) -> None:
        """非法幂等键 10001；不存在任务 10002。"""
        task = await self.create_task()
        bad_key = await self.http.post(_run_path(task["id"]), headers={"Idempotency-Key": "bad key!"})
        missing = await self.http.post(_run_path(9000000000000000999))
        assert bad_key.status_code == 200 and bad_key.json()["code"] == 10001
        assert missing.status_code == 404 and missing.json()["code"] == 10002

    async def test_internal_dispatch_auth_and_service_call(self) -> None:
        """内部派发端点：用户票据拒 401；服务令牌调用返回汇总（有启用任务不触发兜底）。"""
        denied = await self.http.post(_DISPATCH_API)
        assert denied.status_code == 401

        await self.create_task(name=self.slug("dispatch_guard"), cron="0 3 * * *")
        async with service_http("platform", "identity") as client:
            response = await client.post(_DISPATCH_API)
        body = response.json()
        assert response.status_code == 200 and body["code"] == 0, body
        data = body["data"]
        assert set(data) == {"scanned", "dispatched", "skipped", "failed", "failures"}
        assert isinstance(data["scanned"], int) and isinstance(data["failures"], list)
