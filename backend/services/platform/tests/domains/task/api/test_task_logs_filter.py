"""任务执行记录接口状态筛选与响应类型用例（阶段十三 06_01 · Kiwi 3654）。

覆盖：执行记录可选 `status` 筛选（正确列表与总数）、状态 + 分页组合、无匹配空结果、
非法状态拒绝（10001）、任务不存在（70001）与响应字段完整性。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from tests_support.cases import PlatformTenantSessionCase
from tests_support.task import seed_task, seed_task_log

pytestmark = [
    pytest.mark.kiwi_id(3654),
    pytest.mark.xdist_group("task-logs-filter"),
]

_API = "/api/v1/tasks"
_BASE_TIME = datetime(2026, 12, 25, 1, 0, 0, tzinfo=UTC).replace(tzinfo=None)


class TestTaskLogsFilterApi(PlatformTenantSessionCase):
    """执行记录状态筛选接口。"""

    async def _seed_logs(self) -> int:
        """造 5 条覆盖四态的执行记录。"""
        task = await seed_task(
            self.session,
            code=self.slug("logs-filter"),
            name=f"{self.slug('name')}-logs-filter",
        )
        task_id = int(task.id)
        statuses = ConcurrentStableList(("success", "failed", "success", "skipped", "running"))
        for offset, status in enumerate(statuses):
            await seed_task_log(
                self.session,
                task_id=task_id,
                status=status,
                run_id=f"{self.slug('run')}-{offset}",
                started_at=_BASE_TIME + timedelta(minutes=offset),
                cost_time=100 + offset,
                error_msg="执行失败" if status == "failed" else None,
                result="执行成功" if status == "success" else ("跳过说明" if status == "skipped" else None),
            )
        return task_id

    async def test_filter_by_status_and_pagination(self) -> None:
        """按状态返回正确列表与总数，状态 + 分页组合保持开始时间倒序。"""
        task_id = await self._seed_logs()

        all_response = await self.http.get(f"{_API}/{task_id}/logs", params={"size": 50})
        all_body = all_response.json()
        assert all_body["code"] == 0
        assert all_body["data"]["total"] == 5
        assert [item["status"] for item in all_body["data"]["list"]] == [
            "running",
            "skipped",
            "success",
            "failed",
            "success",
        ]
        first = all_body["data"]["list"][0]
        assert set(first) == {
            "id",
            "task_id",
            "run_id",
            "trigger_source",
            "status",
            "retry_count",
            "started_at",
            "finished_at",
            "cost_time",
            "result",
            "error_msg",
        }

        success_page = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "success", "page": 1, "size": 1})
        success_body = success_page.json()
        assert success_body["code"] == 0
        assert success_body["data"]["total"] == 2
        assert len(success_body["data"]["list"]) == 1
        assert success_body["data"]["list"][0]["status"] == "success"
        assert success_body["data"]["list"][0]["started_at"] == "2026-12-25T01:02:00"
        assert success_body["data"]["page"] == 1
        assert success_body["data"]["size"] == 1

        failed_response = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "failed", "size": 10})
        failed_body = failed_response.json()
        assert failed_body["data"]["total"] == 1
        assert failed_body["data"]["list"][0]["status"] == "failed"
        assert failed_body["data"]["list"][0]["error_msg"] == "执行失败"

        skipped_response = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "skipped", "size": 10})
        skipped_body = skipped_response.json()
        assert skipped_body["data"]["total"] == 1
        assert skipped_body["data"]["list"][0]["result"] == "跳过说明"

        running_response = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "running", "size": 10})
        running_body = running_response.json()
        assert running_body["data"]["total"] == 1
        assert running_body["data"]["list"][0]["status"] == "running"

    async def test_filter_empty_result(self) -> None:
        """筛选状态无匹配时返回空列表与 0 总数。"""
        task = await seed_task(
            self.session,
            code=self.slug("logs-empty"),
            name=f"{self.slug('name')}-logs-empty",
        )
        task_id = int(task.id)
        await seed_task_log(self.session, task_id=task_id, status="success", started_at=_BASE_TIME)

        response = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "failed"})

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["total"] == 0  # premise: own-data 本用例任务按命名空间独立造数，该状态未写入任何记录
        assert body["data"]["list"] == []  # premise: own-data 同上，仅查本用例任务且无 failed 记录

    async def test_rejects_invalid_status(self) -> None:
        """非法状态值直接拒绝（10001）。"""
        task_id = await self._seed_logs()

        response = await self.http.get(f"{_API}/{task_id}/logs", params={"status": "unknown"})

        assert response.json()["code"] == 10001

    async def test_rejects_missing_task_with_status(self) -> None:
        """任务不存在仍按 70001 拒绝（不因筛选参数短路校验顺序）。"""
        response = await self.http.get(f"{_API}/9000000000000000003/logs", params={"status": "success"})

        assert response.json()["code"] == 70001
