"""工作流实例列表查询与详情记录口径（Kiwi 3599，04_01）。

覆盖管理端实例列表 `GET /api/v1/wf/instances`：状态逗号多值 IN 去重与校验、业务类型 / 业务单据 /
发起人 / 流程标识 / 时间精确过滤、默认排序与白名单、分页、未登录 401；复核既有详情与审批记录端点
字段与错误码；断言查询路由权限绑定 `wf:query` 及拒绝 30001 / 403。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.permission.base import BasePermissionChecker
from bms_workflow.domains.workflow.api import query as query_api
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from tests_support.service_cases import WorkflowCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3599)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _single_xml(name: str = "实例单节点") -> str:
    """单用户任务流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_iq_single" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _two_step_xml(name: str = "实例两步") -> str:
    """两用户任务顺序流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_iq_two" name="{name}" isExecutable="true">'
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


class _DenyChecker(BasePermissionChecker):
    """权限拒绝检查器替身。"""

    auto_register = False

    def check(self, code: str) -> bool:
        """恒拒绝。"""
        del code
        return False


def _deny_checker(_request: object) -> BasePermissionChecker:
    """恒返回拒绝检查器的提供者替身。"""
    return _DenyChecker()


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """递归收集路由依赖闭包中的 `wf:*` 权限码。"""
    codes: ConcurrentStableSet[str] = ConcurrentStableSet()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        closure = getattr(dependant.call, "__closure__", None)
        if closure is not None:
            for cell in closure:
                try:
                    value = cell.cell_contents
                except ValueError:  # pragma: no cover - 空闭包单元不携带权限码
                    continue
                if isinstance(value, str) and value.startswith("wf:"):
                    codes.add(value)
        stack.extend(dependant.dependencies)
    return codes


class TestInstanceQueries(WorkflowCase):
    """实例列表与详情记录口径 HTTP 用例（系统宿主真实服务）。"""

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
                "initiator_name": "实例发起人",
            },
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def _update_instance(self, instance_id: int, **values: object) -> None:
        async with _open_tenant() as session, session.begin():
            updated = await WfInstanceRepository(session).update(instance_id, **values)
            assert updated is not None

    async def test_instance_list_filters_sort_pagination(
        self,
    ) -> None:  # premise: own-data 查询按本用例唯一 business_type 筛选
        """实例列表：状态多值 IN、业务 / 发起人 / 流程 / 时间过滤、排序分页与错误码。"""
        key = self.slug("inst_flow")
        await self._publish(key, _single_xml("实例列表流程"))
        btype = self.slug("inst_type")
        id_running = await self._start(key, self.slug("inst_run"), business_type=btype)
        id_other = await self._start(key, self.slug("inst_other"), business_type=btype)
        await self._update_instance(id_other, initiator_id=2002, status="abnormal")
        id_finished = await self._start(key, self.slug("inst_fin"), business_type=btype)
        await self._update_instance(id_finished, status="finished")

        listed = await self.http.get(f"{_API}/instances", params={"business_type": btype})
        self.assert_no_error(listed)
        data = listed.json()["data"]
        assert data["total"] == 3
        assert {int(item["id"]) for item in data["list"]} == {id_running, id_other, id_finished}
        assert all(
            isinstance(item["id"], str) and item["definition_key"] == key and item["definition_version"] == 1
            for item in data["list"]
        )

        multi = await self.http.get(
            f"{_API}/instances",
            params={"business_type": btype, "status": "running,abnormal,running"},
        )
        self.assert_no_error(multi)
        assert {int(item["id"]) for item in multi.json()["data"]["list"]} == {id_running, id_other}
        finished = await self.http.get(f"{_API}/instances", params={"business_type": btype, "status": "finished"})
        self.assert_no_error(finished)
        assert [int(item["id"]) for item in finished.json()["data"]["list"]] == [id_finished]
        bad_status = await self.http.get(f"{_API}/instances", params={"status": "running,bad"})
        assert bad_status.json()["code"] == 10001
        empty_status = await self.http.get(f"{_API}/instances", params={"status": ""})
        assert empty_status.json()["code"] == 10001

        by_biz = await self.http.get(
            f"{_API}/instances", params={"business_type": btype, "business_id": self.slug("inst_other")}
        )
        self.assert_no_error(by_biz)
        assert [int(item["id"]) for item in by_biz.json()["data"]["list"]] == [id_other]
        by_initiator = await self.http.get(f"{_API}/instances", params={"business_type": btype, "initiator_id": 2002})
        self.assert_no_error(by_initiator)
        assert [int(item["id"]) for item in by_initiator.json()["data"]["list"]] == [id_other]
        by_key = await self.http.get(f"{_API}/instances", params={"definition_key": key})
        self.assert_no_error(by_key)
        assert by_key.json()["data"]["total"] >= 3
        now = datetime.now(UTC).replace(tzinfo=None)
        in_range = await self.http.get(
            f"{_API}/instances",
            params={
                "business_type": btype,
                "start_at": (now - timedelta(minutes=5)).replace(tzinfo=UTC).isoformat(),
                "end_at": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        self.assert_no_error(in_range)
        assert in_range.json()["data"]["total"] == 3
        future = await self.http.get(
            f"{_API}/instances",
            params={"business_type": btype, "start_at": (now + timedelta(hours=1)).isoformat()},
        )
        self.assert_no_error(future)
        assert future.json()["data"]["total"] == 0  # premise: own-data 按本用例唯一 business_type 筛选
        bad_range = await self.http.get(
            f"{_API}/instances",
            params={
                "business_type": btype,
                "start_at": (now + timedelta(hours=1)).isoformat(),
                "end_at": now.isoformat(),
            },
        )
        assert bad_range.json()["code"] == 10001
        sorted_resp = await self.http.get(
            f"{_API}/instances",
            params={"business_type": btype, "order_by": "started_at", "order": "asc"},
        )
        self.assert_no_error(sorted_resp)
        unknown_sort = await self.http.get(
            f"{_API}/instances", params={"business_type": btype, "order_by": "unknown_field"}
        )
        self.assert_no_error(unknown_sort)
        assert unknown_sort.json()["data"]["total"] == 3
        paged = await self.http.get(f"{_API}/instances", params={"business_type": btype, "page": 1, "size": 1})
        self.assert_no_error(paged)
        assert paged.json()["data"]["total"] == 3 and len(paged.json()["data"]["list"]) == 1
        unauth = await self.http.get(f"{_API}/instances", headers={"Authorization": ""})
        assert unauth.status_code == 401

    async def test_detail_records_regression_and_permission_wiring(self) -> None:
        """既有详情 / 记录端点回归口径与查询路由权限绑定 / 拒绝。"""
        key = self.slug("detail_flow")
        await self._publish(key, _two_step_xml("详情流程"))
        instance_id = await self._start(key, self.slug("detail_biz"), business_type="test_bill")
        detail = await self.http.get(f"{_API}/instances/{instance_id}")
        self.assert_no_error(detail)
        detail_data = detail.json()["data"]
        assert detail_data["id"] == str(instance_id)
        assert detail_data["bpmn_xml"] == _two_step_xml("详情流程")
        assert [item["node_id"] for item in detail_data["nodes"]] == ["first", "second"]
        assert detail_data["nodes"][0]["status"] == "active"
        assert detail_data["nodes"][1]["status"] == "pending"
        assert detail_data["withdrawable"] is True and detail_data["approvable"] is True

        async with _open_tenant() as session:
            pending = await WfTaskRepository(session).list_pending_for_instance(instance_id)
        task_id = int(pending[0].id)
        approved = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"})
        self.assert_no_error(approved)
        records = await self.http.get(f"{_API}/instances/{instance_id}/records")
        self.assert_no_error(records)
        page = records.json()["data"]
        assert page["total"] == 1
        record = page["list"][0]
        assert record["action"] == "approve" and record["node_id"] == "first"
        assert isinstance(record["id"], str) and isinstance(record["assignee_id"], str)
        assert "variables" not in record

        missing_detail = await self.http.get(f"{_API}/instances/999999999000000001")
        assert missing_detail.json()["code"] == 60001
        missing_records = await self.http.get(f"{_API}/instances/999999999000000001/records")
        assert missing_records.json()["code"] == 60001

        expected = {
            ("GET", "/wf/tasks/todo"): "wf:query",
            ("GET", "/wf/tasks/done"): "wf:query",
            ("GET", "/wf/instances/mine"): "wf:query",
            ("GET", "/wf/instances"): "wf:query",
        }
        actual: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for route in query_api.router.routes:
            assert isinstance(route, APIRoute)
            assert route.methods is not None
            codes = _route_permission_codes(route)
            for method in route.methods:
                actual.set((method, route.path), next(iter(codes)) if codes else "")
        assert dict(actual) == expected

        import bms_core.permission.base as permission_base

        dependency = None
        for route in query_api.router.routes:
            if not isinstance(route, APIRoute) or route.path != "/wf/instances":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                if any(isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:query" for cell in closure):
                    dependency = fn
                    break
            if dependency is not None:
                break
        assert dependency is not None
        self.monkeypatch.setattr(permission_base, "get_permission_checker", _deny_checker)
        request = cast("Any", SimpleNamespace(scope={"state": {}}))
        with pytest.raises(BizPermissionError) as caught:
            await dependency(request)
        assert caught.value.code == 30001 and caught.value.http_status == 403
