"""工作流个人任务中心查询与归属隔离（Kiwi 3598，04_01）。

覆盖我的待办 `GET /api/v1/wf/tasks/todo`、我的已办 `GET /api/v1/wf/tasks/done`、我发起的流程
`GET /api/v1/wf/instances/mine`：归属固有过滤、可见性（待办仅当前用户 pending 且实例 running；
已办不限实例状态；我发起仅当前用户）、业务 / 状态 / 时间精确筛选、默认排序与排序白名单、
分页、响应字段（嵌套实例摘要 / 雪花 ID 字符串 / deadline 可空）、路由顺序与权限 / 参数错误码。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from tests_support.service_cases import WorkflowCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3598)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _single_xml(name: str = "查询单节点") -> str:
    """单用户任务流程（当前测试用户 1001 为审批人）。"""
    return (
        _HEAD + f'<bpmn:process id="p_query_single" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _two_step_xml(name: str = "查询两步") -> str:
    """两用户任务顺序流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_query_two" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


@contextlib.asynccontextmanager
async def _open_tenant() -> AsyncGenerator[DbSession]:
    """测试用租户库会话。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class TestPersonalQueries(WorkflowCase):
    """个人任务中心 HTTP 用例（系统宿主真实服务）。"""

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

    async def _start(self, key: str, biz: str, *, business_type: str) -> int:
        started = await self._post(
            _API + "/instances",
            json={
                "definition_key": key,
                "business_type": business_type,
                "business_id": biz,
                "initiator_name": "查询发起人",
            },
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

    async def test_todo_filters_visibility_order_and_fields(
        self,
    ) -> None:  # premise: own-data 查询按本用例唯一 business_type 筛选
        """待办：归属 / 可见性、默认排序、筛选、分页、字段、参数错误与未登录。"""
        key = self.slug("todo_flow")
        await self._publish(key, _single_xml("待办流程"))
        btype = self.slug("todo_type")

        def biz(suffix: str) -> str:
            return self.slug(f"todo_{suffix}")

        id_a = await self._start(key, biz("a"), business_type=btype)
        id_b = await self._start(key, biz("b"), business_type=btype)
        id_c = await self._start(key, biz("c"), business_type=btype)
        task_a = int((await self._pending(id_a))[0].id)
        task_b = int((await self._pending(id_b))[0].id)
        task_c = int((await self._pending(id_c))[0].id)

        # 他人待办、异常实例残留待办、已取消任务均不进入我的待办
        id_other = await self._start(key, biz("other"), business_type=btype)
        task_other = int((await self._pending(id_other))[0].id)
        await self._update_task(task_other, assignee_id=2002)
        id_abnormal = await self._start(key, biz("abnormal"), business_type=btype)
        await self._update_instance(id_abnormal, status="abnormal")
        id_canceled = await self._start(key, biz("canceled"), business_type=btype)
        task_canceled = int((await self._pending(id_canceled))[0].id)
        await self._update_task(task_canceled, status="canceled")

        now = datetime.now(UTC).replace(tzinfo=None)
        await self._update_task(task_a, deadline=now + timedelta(hours=2))
        await self._update_task(task_b, deadline=now + timedelta(hours=1))
        await self._update_task(task_c, deadline=None)

        todo = await self.http.get(f"{_API}/tasks/todo", params={"business_type": btype})
        self.assert_no_error(todo)
        data = todo.json()["data"]
        assert (data["total"], data["page"], data["size"]) == (3, 1, 20)
        assert [int(item["id"]) for item in data["list"]] == [task_b, task_a, task_c]

        first = data["list"][0]
        assert first["id"] == str(task_b) and first["instance_id"] == str(id_b)
        assert isinstance(first["node_instance_id"], str) and first["node_instance_id"]
        assert (first["node_id"], first["node_name"]) == ("only", "唯一审批")
        assert first["assignee_id"] == "1001" and isinstance(first["assignee_name"], str)
        assert first["status"] == "pending"
        assert first["deadline"] is not None and first["completed_at"] is None and first["created_at"]
        instance = first["instance"]
        assert instance["id"] == str(id_b)
        assert instance["definition_key"] == key and instance["definition_version"] == 1
        assert (instance["business_type"], instance["business_id"]) == (btype, biz("b"))
        assert (instance["initiator_id"], instance["initiator_name"]) == ("1001", "查询发起人")
        assert instance["status"] == "running"
        assert (instance["current_node_id"], instance["current_node_name"]) == ("only", "唯一审批")
        assert instance["started_at"] and instance["ended_at"] is None
        assert data["list"][2]["deadline"] is None

        page_one = await self.http.get(f"{_API}/tasks/todo", params={"business_type": btype, "page": 1, "size": 2})
        self.assert_no_error(page_one)
        assert [int(item["id"]) for item in page_one.json()["data"]["list"]] == [task_b, task_a]
        page_two = await self.http.get(f"{_API}/tasks/todo", params={"business_type": btype, "page": 2, "size": 2})
        self.assert_no_error(page_two)
        assert [int(item["id"]) for item in page_two.json()["data"]["list"]] == [task_c]

        by_business = await self.http.get(
            f"{_API}/tasks/todo", params={"business_type": btype, "business_id": biz("b")}
        )
        self.assert_no_error(by_business)
        assert [int(item["id"]) for item in by_business.json()["data"]["list"]] == [task_b]
        by_key = await self.http.get(f"{_API}/tasks/todo", params={"definition_key": key})
        self.assert_no_error(by_key)
        assert by_key.json()["data"]["total"] >= 3
        by_created = await self.http.get(
            f"{_API}/tasks/todo",
            params={"business_type": btype, "order_by": "created_at", "order": "asc"},
        )
        self.assert_no_error(by_created)
        assert by_created.json()["data"]["total"] == 3
        unknown_sort = await self.http.get(
            f"{_API}/tasks/todo", params={"business_type": btype, "order_by": "unknown_field"}
        )
        self.assert_no_error(unknown_sort)
        assert [int(item["id"]) for item in unknown_sort.json()["data"]["list"]] == [task_b, task_a, task_c]

        aware_start = (now - timedelta(minutes=5)).replace(tzinfo=UTC).isoformat()
        naive_end = (now + timedelta(minutes=5)).isoformat()
        in_range = await self.http.get(
            f"{_API}/tasks/todo",
            params={"business_type": btype, "start_at": aware_start, "end_at": naive_end},
        )
        self.assert_no_error(in_range)
        assert in_range.json()["data"]["total"] == 3
        future = await self.http.get(
            f"{_API}/tasks/todo",
            params={"business_type": btype, "start_at": (now + timedelta(hours=1)).isoformat()},
        )
        self.assert_no_error(future)
        assert future.json()["data"]["total"] == 0  # premise: own-data 按本用例唯一 business_type 筛选
        past = await self.http.get(
            f"{_API}/tasks/todo",
            params={"business_type": btype, "end_at": (now - timedelta(hours=1)).isoformat()},
        )
        self.assert_no_error(past)
        assert past.json()["data"]["total"] == 0  # premise: own-data 按本用例唯一 business_type 筛选
        bad_range = await self.http.get(
            f"{_API}/tasks/todo",
            params={
                "business_type": btype,
                "start_at": (now + timedelta(hours=1)).isoformat(),
                "end_at": now.isoformat(),
            },
        )
        assert bad_range.json()["code"] == 10001
        bad_page = await self.http.get(f"{_API}/tasks/todo", params={"page": 101})
        assert bad_page.json()["code"] == 10001
        bad_size = await self.http.get(f"{_API}/tasks/todo", params={"size": 201})
        assert bad_size.json()["code"] == 10001
        unauth = await self.http.get(f"{_API}/tasks/todo", headers={"Authorization": ""})
        assert unauth.status_code == 401

    async def test_done_history_and_time_filter(self) -> None:  # premise: own-data 查询按本用例唯一 business_type 筛选
        """已办：仅当前用户 done、含仍运行实例的已完成任务、按 completed_at 过滤与排序。"""
        key = self.slug("done_flow")
        await self._publish(key, _two_step_xml("已办流程"))
        btype = self.slug("done_type")

        id_running = await self._start(key, self.slug("done_run"), business_type=btype)
        task_done = int((await self._pending(id_running))[0].id)
        approved = await self._post(f"{_API}/tasks/{task_done}/approve", json={"action": "approve"})
        self.assert_no_error(approved)
        assert approved.json()["data"]["status"] == "running"

        id_cancel = await self._start(key, self.slug("done_cancel"), business_type=btype)
        task_cancel = int((await self._pending(id_cancel))[0].id)
        await self._update_task(task_cancel, status="canceled")

        id_other = await self._start(key, self.slug("done_other"), business_type=btype)
        task_other = int((await self._pending(id_other))[0].id)
        now = datetime.now(UTC).replace(tzinfo=None)
        await self._update_task(task_other, assignee_id=2002, status="done", completed_at=now)

        done = await self.http.get(f"{_API}/tasks/done", params={"business_type": btype})
        self.assert_no_error(done)
        data = done.json()["data"]
        assert data["total"] == 1
        item = data["list"][0]
        assert int(item["id"]) == task_done and item["status"] == "done"
        assert item["completed_at"] is not None and item["instance"]["status"] == "running"
        assert item["instance_id"] == str(id_running)

        in_range = await self.http.get(
            f"{_API}/tasks/done",
            params={
                "business_type": btype,
                "start_at": (now - timedelta(minutes=5)).isoformat(),
                "end_at": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        self.assert_no_error(in_range)
        assert in_range.json()["data"]["total"] == 1
        future = await self.http.get(
            f"{_API}/tasks/done",
            params={"business_type": btype, "start_at": (now + timedelta(hours=1)).isoformat()},
        )
        self.assert_no_error(future)
        assert future.json()["data"]["total"] == 0
        bad_range = await self.http.get(
            f"{_API}/tasks/done",
            params={
                "business_type": btype,
                "start_at": (now + timedelta(hours=1)).isoformat(),
                "end_at": now.isoformat(),
            },
        )
        assert bad_range.json()["code"] == 10001
        sorted_resp = await self.http.get(
            f"{_API}/tasks/done",
            params={"business_type": btype, "order_by": "completed_at", "order": "asc"},
        )
        self.assert_no_error(sorted_resp)
        unknown_sort = await self.http.get(
            f"{_API}/tasks/done", params={"business_type": btype, "order_by": "unknown_field"}
        )
        self.assert_no_error(unknown_sort)
        assert unknown_sort.json()["data"]["total"] == 1
        unauth = await self.http.get(f"{_API}/tasks/done", headers={"Authorization": ""})
        assert unauth.status_code == 401

    async def test_mine_ownership_status_multi_and_route_order(
        self,
    ) -> None:  # premise: own-data 查询按本用例唯一 business_type 与当前用户筛选
        """我发起：归属隔离、状态多值 IN、时间 / 业务过滤、排序分页与路由不被详情吞并。"""
        key = self.slug("mine_flow")
        await self._publish(key, _single_xml("我发起流程"))
        btype = self.slug("mine_type")
        id_running = await self._start(key, self.slug("mine_run"), business_type=btype)
        id_other = await self._start(key, self.slug("mine_other"), business_type=btype)
        await self._update_instance(id_other, initiator_id=2002)
        id_abnormal = await self._start(key, self.slug("mine_abn"), business_type=btype)
        await self._update_instance(id_abnormal, status="abnormal")

        mine = await self.http.get(f"{_API}/instances/mine", params={"business_type": btype})
        self.assert_no_error(mine)
        data = mine.json()["data"]
        assert data["total"] == 2
        assert {int(item["id"]) for item in data["list"]} == {id_running, id_abnormal}
        assert all(item["initiator_id"] == "1001" for item in data["list"])
        assert {"list", "total", "page", "size"} <= set(data)

        multi = await self.http.get(
            f"{_API}/instances/mine",
            params={"business_type": btype, "status": "abnormal,running,running"},
        )
        self.assert_no_error(multi)
        assert multi.json()["data"]["total"] == 2
        finished = await self.http.get(f"{_API}/instances/mine", params={"business_type": btype, "status": "finished"})
        self.assert_no_error(finished)
        assert finished.json()["data"]["total"] == 0  # premise: own-data 按本用例唯一 business_type 与当前用户筛选
        bad_status = await self.http.get(f"{_API}/instances/mine", params={"status": "running,bad"})
        assert bad_status.json()["code"] == 10001
        empty_status = await self.http.get(f"{_API}/instances/mine", params={"status": ""})
        assert empty_status.json()["code"] == 10001

        by_biz = await self.http.get(f"{_API}/instances/mine", params={"business_id": self.slug("mine_run")})
        self.assert_no_error(by_biz)
        assert [int(item["id"]) for item in by_biz.json()["data"]["list"]] == [id_running]
        by_key = await self.http.get(f"{_API}/instances/mine", params={"definition_key": key})
        self.assert_no_error(by_key)
        assert by_key.json()["data"]["total"] >= 2
        now = datetime.now(UTC).replace(tzinfo=None)
        in_range = await self.http.get(
            f"{_API}/instances/mine",
            params={
                "business_type": btype,
                "start_at": (now - timedelta(minutes=5)).replace(tzinfo=UTC).isoformat(),
                "end_at": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        self.assert_no_error(in_range)
        assert in_range.json()["data"]["total"] == 2
        future = await self.http.get(
            f"{_API}/instances/mine",
            params={"business_type": btype, "start_at": (now + timedelta(hours=1)).isoformat()},
        )
        self.assert_no_error(future)
        assert future.json()["data"]["total"] == 0  # premise: own-data 按本用例唯一 business_type 与当前用户筛选
        bad_range = await self.http.get(
            f"{_API}/instances/mine",
            params={
                "business_type": btype,
                "start_at": (now + timedelta(hours=1)).isoformat(),
                "end_at": now.isoformat(),
            },
        )
        assert bad_range.json()["code"] == 10001
        sorted_resp = await self.http.get(
            f"{_API}/instances/mine",
            params={"business_type": btype, "order_by": "started_at", "order": "asc"},
        )
        self.assert_no_error(sorted_resp)
        unknown_sort = await self.http.get(
            f"{_API}/instances/mine", params={"business_type": btype, "order_by": "unknown_field"}
        )
        self.assert_no_error(unknown_sort)
        paged = await self.http.get(f"{_API}/instances/mine", params={"business_type": btype, "page": 1, "size": 1})
        self.assert_no_error(paged)
        assert paged.json()["data"]["total"] == 2 and len(paged.json()["data"]["list"]) == 1
        unauth = await self.http.get(f"{_API}/instances/mine", headers={"Authorization": ""})
        assert unauth.status_code == 401

    async def test_repository_filters_without_http_branch_variants(self) -> None:
        """仓储层计数 / 查询补充分支（软删实例不计入待办计数、状态空集与时间单边）。"""
        count_user = self.user_id()
        key = self.slug("todo_repo")
        await self._publish(key, _single_xml("仓储补充"))
        btype = self.slug("repo_type")
        active_id = await self._start(key, self.slug("repo_a"), business_type=btype)
        deleted_id = await self._start(key, self.slug("repo_b"), business_type=btype)
        active_task = int((await self._pending(active_id))[0].id)
        deleted_task = int((await self._pending(deleted_id))[0].id)
        await self._update_task(active_task, assignee_id=count_user)
        await self._update_task(deleted_task, assignee_id=count_user)
        async with _open_tenant() as session, session.begin():
            deleted = await WfInstanceRepository(session).get(deleted_id)
            assert deleted is not None
            deleted.soft_delete()
            await session.flush()
        async with _open_tenant() as session:
            count = await WfTaskRepository(session).count_pending_for_assignee(count_user)
        assert count == 1
