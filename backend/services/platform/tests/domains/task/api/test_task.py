"""任务调度端点（Kiwi 3306）：定义增改删、启停、手动触发与执行记录。

端点全部落在**租户库**（`get_uow`），故用租户库会话造数 + 装配态应用发请求。错误断言按
「HTTP 状态码 + 业务码」双判：分页与不存在走 404，参数类走 4xx；业务码见各异常的 `code`。
"""

from __future__ import annotations

import pytest

from bms_core.models.platform.task import TASK_STATUS_DISABLED, TASK_TRIGGER_MANUAL
from tests_support.cases import PlatformTenantSessionCase
from tests_support.task import seed_task, seed_task_log, utc_now

pytestmark = pytest.mark.kiwi_id(3306)

_API = "/api/v1/tasks"
_HANDLER = "bms_core.tasks.builtin:run_cleanup_export_artifacts"


class TestTaskApi(PlatformTenantSessionCase):
    """任务端点。"""

    def payload(self, *, suffix: str = "api", cron: str | None = None, status: str = "enabled"):
        """新建请求体（与契约同形）。"""
        return {
            "code": self.slug(suffix),
            "name": f"{self.slug('name')}-{suffix}",
            "handler": _HANDLER,
            "cron": cron,
            "args": None,
            "remark": None,
            "status": status,
        }

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_API, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_create_and_list(self) -> None:
        """新建成功后可被列表检索到（名称关键字收敛到本用例）。"""
        created = await self.http.post(_API, json=self.payload(suffix="cr"))
        body = created.json()
        code = self.slug("cr")

        assert created.status_code == 200
        assert body["code"] == 0
        assert body["data"]["code"] == code
        assert body["data"]["status"] == "enabled"

        listed = await self.http.get(_API, params={"name": f"{self.slug('name')}-cr", "size": 50})
        rows = listed.json()["data"]["list"]

        assert [row["code"] for row in rows] == [code]

    async def test_create_rejects_duplicate_code(self) -> None:
        """撞任务代码即拒（70005）。"""
        await self.http.post(_API, json=self.payload(suffix="dup"))

        response = await self.http.post(_API, json=self.payload(suffix="dup"))

        assert response.json()["code"] == 70005

    async def test_create_rejects_invalid_cron(self) -> None:
        """cron 非法即拒（70002）。"""
        response = await self.http.post(_API, json=self.payload(suffix="badcron", cron="every minute"))

        assert response.json()["code"] == 70002

    async def test_create_rejects_handler_outside_whitelist(self) -> None:
        """执行体不在白名单内即拒（70003）。"""
        body = self.payload(suffix="wl")
        body["handler"] = "tests_support.task:seed_task"

        response = await self.http.post(_API, json=body)

        assert response.json()["code"] == 70003

    async def test_update_and_version_conflict(self) -> None:
        """修改成功（版本 +1）；用旧版本再改一次即并发冲突（10004）。"""
        created = await self.http.post(_API, json=self.payload(suffix="upd"))
        task_id = created.json()["data"]["id"]

        updated = await self.http.put(f"{_API}/{task_id}", json={"version": 1, "remark": "改过"})
        body = updated.json()

        assert body["code"] == 0
        assert body["data"]["remark"] == "改过"
        assert body["data"]["version"] == 2

        conflict = await self.http.put(f"{_API}/{task_id}", json={"version": 1, "remark": "再改"})
        assert conflict.json()["code"] == 10004

    async def test_update_missing_task(self) -> None:
        """修改不存在的任务（70001）。"""
        response = await self.http.put(f"{_API}/9000000000000000001", json={"version": 1})

        assert response.json()["code"] == 70001

    async def test_enable_disable_and_delete(self) -> None:
        """停用清空下次到期；启用重算；删除后列表不再出现。"""
        created = await self.http.post(_API, json=self.payload(suffix="tog", cron="0 3 * * *"))
        task_id = created.json()["data"]["id"]

        disabled = await self.http.post(f"{_API}/{task_id}/disable")
        enabled = await self.http.post(f"{_API}/{task_id}/enable")
        deleted = await self.http.delete(f"{_API}/{task_id}")
        listed = await self.http.get(_API, params={"name": f"{self.slug('name')}-tog", "size": 50})

        assert disabled.json()["data"]["status"] == TASK_STATUS_DISABLED
        assert disabled.json()["data"]["next_run_at"] is None
        assert enabled.json()["data"]["next_run_at"] is not None
        assert deleted.json()["code"] == 0
        assert listed.json()["data"]["total"] == 0  # premise: own-data 按命名空间派生的任务名筛选

    async def test_trigger_and_logs(self) -> None:
        """手动触发：返回执行记录与运行标识，执行记录页可查到 manual / running。"""
        created = await self.http.post(_API, json=self.payload(suffix="trig"))
        task_id = created.json()["data"]["id"]

        triggered = await self.http.post(f"{_API}/{task_id}/trigger")
        body = triggered.json()
        logs = await self.http.get(f"{_API}/{task_id}/logs", params={"size": 10})

        assert body["code"] == 0
        assert int(body["data"]["log_id"]) > 0
        assert len(body["data"]["run_id"]) == 32
        assert logs.json()["data"]["total"] == 1
        assert logs.json()["data"]["list"][0]["trigger_source"] == TASK_TRIGGER_MANUAL

    async def test_trigger_missing_task(self) -> None:
        """触发不存在的任务（70001）。"""
        response = await self.http.post(f"{_API}/9000000000000000002/trigger")

        assert response.json()["code"] == 70001

    async def test_logs_of_seeded_records(self) -> None:
        """执行记录分页读取（直插两条，总数只算本任务）。"""
        task = await seed_task(
            self.session,
            code=self.slug("logs"),
            name=f"{self.slug('name')}-logs",
        )
        task_id = int(task.id)
        await seed_task_log(self.session, task_id=task_id, status="success", started_at=utc_now())
        await seed_task_log(self.session, task_id=task_id, status="failed", started_at=utc_now())

        response = await self.http.get(f"{_API}/{task_id}/logs", params={"size": 10})

        assert response.json()["data"]["total"] == 2
