"""工作流内部待办计数鉴权与计数口径（Kiwi 3600，04_01）。

覆盖 `GET /api/v1/wf/internal/todo-count`：`platform` 服务身份按显式 `user_id` 返回 `{count}`；
计数口径与待办可见集合一致（仅 `pending` 任务且实例 `running`、按任务条数、软删不计、异常实例 /
已取消 / 他人任务不计）；用户令牌 / 网关票据 / 空主体 / 无凭证拒绝；`user_id` 缺失 / 0 / 负数按
参数非法 `10001`。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_workflow.domains.workflow.api import query as query_api
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from tests_support.service_cases import WorkflowCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3600)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_INTERNAL = _API + "/internal/todo-count"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _single_xml(name: str = "计数单节点") -> str:
    """单用户任务流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_count_single" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


@contextlib.asynccontextmanager
async def _open_tenant() -> AsyncGenerator[DbSession]:
    """测试用租户库会话。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class TestTodoCount(WorkflowCase):
    """内部待办计数接口 HTTP 用例（系统宿主真实服务）。"""

    _auto_post_seq: int = 0

    async def _post(self, path: str, **kwargs: Any) -> Any:
        """自动补必填幂等头。"""
        headers = kwargs.pop("headers", None)
        merged: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        if headers is not None:
            for key, value in dict(headers).items():
                merged.set(str(key), str(value))
        if "Idempotency-Key" not in merged:
            self._auto_post_seq += 1
            merged.set("Idempotency-Key", self.slug(f"auto_{self._auto_post_seq}"))
        kwargs["headers"] = dict(merged)
        return await self.http.post(path, **kwargs)

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self._post(_PROCESSES, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self._post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

    async def _start(self, key: str, biz: str) -> int:
        started = await self._post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "test_bill", "business_id": biz},
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def _pending(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        async with _open_tenant() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _update_task(self, task_id: int, **values: object) -> None:
        async with _open_tenant() as session, session.begin():
            updated = await WfTaskRepository(session).update(task_id, **values)
            assert updated is not None

    async def _update_instance(self, instance_id: int, **values: object) -> None:
        async with _open_tenant() as session, session.begin():
            updated = await WfInstanceRepository(session).update(instance_id, **values)
            assert updated is not None

    async def test_internal_count_service_identity_and_scope(self) -> None:
        """平台服务身份按用户计数；口径与待办可见集合一致；认证与参数拒绝。"""
        key = self.slug("count_flow")
        await self._publish(key, _single_xml("计数流程"))
        count_user = self.user_id()

        id_active = await self._start(key, self.slug("count_active"))
        id_active2 = await self._start(key, self.slug("count_active2"))
        id_abnormal = await self._start(key, self.slug("count_abnormal"))
        id_canceled = await self._start(key, self.slug("count_canceled"))
        id_deleted = await self._start(key, self.slug("count_deleted"))
        id_other = await self._start(key, self.slug("count_other"))

        active_task = int((await self._pending(id_active))[0].id)
        active2_task = int((await self._pending(id_active2))[0].id)
        abnormal_task = int((await self._pending(id_abnormal))[0].id)
        canceled_task = int((await self._pending(id_canceled))[0].id)
        deleted_task = int((await self._pending(id_deleted))[0].id)
        other_task = int((await self._pending(id_other))[0].id)
        for task_id in (active_task, active2_task, abnormal_task, canceled_task, deleted_task):
            await self._update_task(task_id, assignee_id=count_user)
        await self._update_task(other_task, assignee_id=count_user + 7)
        await self._update_instance(id_abnormal, status="abnormal")
        await self._update_task(canceled_task, status="canceled")
        async with _open_tenant() as session, session.begin():
            deleted = await WfInstanceRepository(session).get(id_deleted)
            assert deleted is not None
            deleted.soft_delete()
            await session.flush()

        async with service_http("workflow", "platform") as client:
            counted = await client.get(_INTERNAL, params={"user_id": count_user})
            empty_user = await client.get(_INTERNAL, params={"user_id": count_user + 99})
            missing_user = await client.get(_INTERNAL)
            zero_user = await client.get(_INTERNAL, params={"user_id": 0})
            negative_user = await client.get(_INTERNAL, params={"user_id": -1})
        self.assert_no_error(counted)
        assert counted.json()["data"] == {"count": 2}
        self.assert_no_error(empty_user)
        assert empty_user.json()["data"] == {"count": 0}
        assert missing_user.json()["code"] == 10001
        assert zero_user.json()["code"] == 10001
        assert negative_user.json()["code"] == 10001

        user_token = await self.http.get(_INTERNAL, params={"user_id": count_user})
        assert user_token.status_code in (401, 403)
        no_token = await self.http.get(_INTERNAL, params={"user_id": count_user}, headers={"Authorization": ""})
        assert no_token.status_code == 401
        async with service_http("workflow", "gateway") as gateway_client:
            gateway = await gateway_client.get(_INTERNAL, params={"user_id": count_user})
        assert gateway.status_code == 403 and gateway.json()["code"] == 30001
        async with service_http("workflow", "") as empty_client:
            empty = await empty_client.get(_INTERNAL, params={"user_id": count_user})
        assert empty.status_code == 401

        # 内部路由不挂用户权限码依赖，路由级依赖承载能力 / 服务白名单
        internal_routes = [
            route
            for route in query_api.internal_router.routes
            if isinstance(route, APIRoute) and route.path == "/wf/internal/todo-count"
        ]
        assert len(internal_routes) == 1
        route = internal_routes[0]
        assert "GET" in (route.methods or set())
