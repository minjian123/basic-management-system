"""流程实例启动与详情接口契约测试（Kiwi 3576）。

覆盖：
- 管理端 `POST /api/v1/wf/instances`：登录态 + `wf:approve`、`Idempotency-Key` 必填、参数校验、
  启动摘要字段、同键幂等回放、参数 / 业务错误码（60001 / 60002 / 10001）；
- 内部 `POST /api/v1/wf/internal/instances`：能力分配鉴权（无令牌 / 用户令牌 / 空服务主体 401、
  网关票据 403 + 30001、已授权产品服务身份成功、`initiator_id` 必填）；
- 实例详情 `GET /api/v1/wf/instances/{instance_id}`：`wf:query`、摘要 + 固定版本 `bpmn_xml`（含 DI）
  + `abnormal_reason`、不存在 60001、非法 ID 10001、不返回 `nodes`；
- 操作日志自动留痕与权限码绑定。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.permission.base import BasePermissionChecker
from bms_core.workflow.base import ProcessInstance
from bms_core.workflow.errors import WorkflowDefinitionNotFoundError
from bms_workflow.domains.workflow.api.instance import (
    _start_and_read_summary,
    get_process_instance,
    internal_router,
)
from bms_workflow.domains.workflow.api.instance import router as instance_router
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceStartRequest
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3576)

_API = "/api/v1/wf/instances"
_INTERNAL = "/api/v1/wf/internal/instances"
_PROCESSES = "/api/v1/wf/processes"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'
_VARIABLES = ' bms:variables=\'{"amount":"number","vip":"boolean"}\''


def _seq_xml(name: str = "接口流程") -> str:
    """两用户任务顺序流程（含 bms:variables 声明）。"""
    return (
        _HEAD + f'<bpmn:process id="p_api_seq" name="{name}" isExecutable="true"{_VARIABLES}>'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _single_xml(name: str = "接口单节点") -> str:
    """单用户任务流程（用于版本固定 / v2）。"""
    return (
        _HEAD + f'<bpmn:process id="p_api_single" name="{name}" isExecutable="true"{_VARIABLES}>'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="g1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="g2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class TestInstanceApi(WorkflowCase):
    """流程实例 HTTP 用例（系统宿主真实服务）。"""

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

    async def test_start_detail_idempotency_and_version_fixed(self) -> None:
        """管理端启动 → 幂等回放 → 详情含固定版本 XML → v2 发布不影响在途详情。"""
        key = self.slug("apiflow")
        await self._publish(key, _seq_xml("接口流程"))
        biz = self.slug("biz_flow")
        idem = self.slug("idem_flow")
        headers = {"Idempotency-Key": idem}
        payload = {
            "definition_key": key,
            "business_type": "test_bill",
            "business_id": biz,
            "variables": {"amount": 100, "vip": False},
            "initiator_name": "接口发起",
        }
        started = await self.http.post(_API, json=payload, headers=headers)
        self.assert_no_error(started)
        data = started.json()["data"]
        assert isinstance(data["id"], str)
        assert data["definition_key"] == key
        assert data["definition_version"] == 1
        assert data["business_type"] == "test_bill" and data["business_id"] == biz
        assert data["initiator_name"] == "接口发起"
        assert isinstance(data["initiator_id"], str) and data["initiator_id"]
        assert data["status"] == "running"
        assert data["current_node_id"] == "first" and data["current_node_name"] == "第一步"
        assert data["started_at"] and data["ended_at"] is None
        assert "bpmn_xml" not in data and "abnormal_reason" not in data

        replay = await self.http.post(_API, json=payload, headers=headers)
        self.assert_no_error(replay)
        assert replay.json()["data"]["id"] == data["id"]
        assert replay.json()["data"]["status"] == "running"
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            rows = await WfInstanceRepository(cast("DbSession", session)).list_by_business("test_bill", biz)
            assert len(rows) == 1 and int(rows[0].id) == int(data["id"])

        detail = await self.http.get(f"{_API}/{data['id']}")
        self.assert_no_error(detail)
        detail_data = detail.json()["data"]
        assert detail_data["id"] == data["id"]
        assert detail_data["bpmn_xml"] == _seq_xml("接口流程")
        assert detail_data["abnormal_reason"] is None
        assert [item["node_id"] for item in detail_data["nodes"]] == ["first", "second"]
        assert detail_data["nodes"][0]["status"] == "active"
        assert detail_data["nodes"][1]["status"] == "pending"
        assert isinstance(detail_data["withdrawable"], bool)
        assert isinstance(detail_data["approvable"], bool)

        # 发布 v2 后既有实例详情仍返回 v1 XML（含业务字段不变）
        v2_ok = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": _single_xml("接口二版")})
        self.assert_no_error(v2_ok)
        deployed_v2 = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed_v2)
        assert deployed_v2.json()["data"]["definition_version"] == 2
        detail_again = await self.http.get(f"{_API}/{data['id']}")
        self.assert_no_error(detail_again)
        assert detail_again.json()["data"]["bpmn_xml"] == _seq_xml("接口流程")
        assert detail_again.json()["data"]["definition_version"] == 1

        # 管理端新启动走最新已发布版本 v2（不同业务单据）
        second = await self.http.post(
            _API,
            json={
                "definition_key": key,
                "business_type": "test_bill",
                "business_id": self.slug("biz_flow2"),
                "variables": {"amount": 1, "vip": True},
            },
            headers={"Idempotency-Key": self.slug("idem_flow2")},
        )
        self.assert_no_error(second)
        assert second.json()["data"]["definition_version"] == 2
        assert second.json()["data"]["current_node_id"] == "only"

        # 异常实例详情回显异常原因
        async with shared_session(shared_tenant_url(), read_only=False) as session, session.begin():
            await WfInstanceRepository(cast("DbSession", session)).update(
                int(data["id"]), status="abnormal", abnormal_reason="engine_error: 故障"
            )
        abnormal_detail = await self.http.get(f"{_API}/{data['id']}")
        self.assert_no_error(abnormal_detail)
        assert abnormal_detail.json()["data"]["status"] == "abnormal"
        assert abnormal_detail.json()["data"]["abnormal_reason"] == "engine_error: 故障"

    async def test_start_validation_errors_and_duplicate_active(self) -> None:
        """缺幂等键 / 参数非法 / 定义不存在 / 活跃实例重复 / 变量非法返回对应错误码。"""
        key = self.slug("apierr")
        await self._publish(key, _seq_xml("接口错误流程"))
        biz = self.slug("biz_err")
        body = {
            "definition_key": key,
            "business_type": "test_bill",
            "business_id": biz,
            "variables": {"amount": 1, "vip": False},
        }
        missing_header = await self.http.post(_API, json=body)
        assert missing_header.json()["code"] == 10001

        bad_key = await self.http.post(
            _API,
            json={**body, "definition_key": "Bad-Key"},
            headers={"Idempotency-Key": self.slug("idem_badkey")},
        )
        assert bad_key.json()["code"] == 10001

        missing_def = await self.http.post(
            _API,
            json={**body, "definition_key": self.slug("notfound")},
            headers={"Idempotency-Key": self.slug("idem_notfound")},
        )
        assert missing_def.json()["code"] == 60001

        invalid_vars = await self.http.post(
            _API,
            json={**body, "variables": {"amount": "bad"}},
            headers={"Idempotency-Key": self.slug("idem_badvars")},
        )
        assert invalid_vars.json()["code"] == 60002
        assert invalid_vars.json()["data"]["reason"] == "invalid_variables"

        first = await self.http.post(_API, json=body, headers={"Idempotency-Key": self.slug("idem_ok")})
        self.assert_no_error(first)
        duplicate = await self.http.post(_API, json=body, headers={"Idempotency-Key": self.slug("idem_dup")})
        assert duplicate.json()["code"] == 60002
        assert duplicate.json()["data"]["reason"] == "duplicate_running"

        missing_detail = await self.http.get(f"{_API}/999999999")
        assert missing_detail.json()["code"] == 60001
        assert missing_detail.json()["data"]["reason"] == "instance_not_found"
        bad_id = await self.http.get(f"{_API}/0")
        assert bad_id.json()["code"] == 10001

    async def test_internal_start_service_identity(self) -> None:
        """内部启动：能力分配鉴权成功并回显发起人；无 / 用户令牌 / 空主体 401，网关 403。"""
        key = self.slug("apiinternal")
        await self._publish(key, _seq_xml("内部启动流程"))
        provider = "biz"
        initiator_id = self.user_id()
        payload = {
            "definition_key": key,
            "business_type": "test_bill",
            "business_id": self.slug("biz_internal"),
            "variables": {"amount": 5, "vip": True},
            "initiator_id": str(initiator_id),
            "initiator_name": "产品服务发起",
        }
        headers = {"Idempotency-Key": self.slug("idem_internal")}
        async with service_http("workflow", provider, domains=("workflow",)) as client:
            started = await client.post(_INTERNAL, json=payload, headers=headers)
        self.assert_no_error(started)
        data = started.json()["data"]
        assert data["initiator_id"] == str(initiator_id)
        assert data["initiator_name"] == "产品服务发起"
        assert data["status"] == "running"

        async with service_http("workflow", provider, domains=("workflow",)) as client:
            missing_initiator = await client.post(
                _INTERNAL,
                json={k: v for k, v in payload.items() if k != "initiator_id"},
                headers={"Idempotency-Key": self.slug("idem_noinit")},
            )
        assert missing_initiator.json()["code"] == 10001

        no_token = await self.http.post(_INTERNAL, json=payload, headers={"Authorization": ""})
        assert no_token.status_code == 401
        user_token = await self.http.post(_INTERNAL, json=payload, headers=headers)
        assert user_token.status_code == 401

        gateway_payload = {**payload, "business_id": self.slug("biz_gateway")}
        async with service_http("workflow", "gateway") as gateway_client:
            gateway_resp = await gateway_client.post(
                _INTERNAL, json=gateway_payload, headers={"Idempotency-Key": self.slug("idem_gw")}
            )
        assert gateway_resp.status_code == 403
        assert gateway_resp.json()["code"] == 30001

        empty_payload = {**payload, "business_id": self.slug("biz_empty")}
        async with service_http("workflow", "") as empty_client:
            empty_resp = await empty_client.post(
                _INTERNAL, json=empty_payload, headers={"Idempotency-Key": self.slug("idem_empty")}
            )
        assert empty_resp.status_code == 401
        assert empty_resp.json()["code"] == 20001

    async def test_instance_endpoints_require_auth_and_operation_log(self) -> None:
        """管理端启动 / 详情无凭证 401；启动成功自动落操作日志（wf:approve）。"""
        headers = {"Authorization": ""}
        unauth_start = await self.http.post(_API, json={}, headers=headers)
        unauth_detail = await self.http.get(f"{_API}/1", headers=headers)
        assert unauth_start.status_code == 401
        assert unauth_detail.status_code == 401

        key = self.slug("apiaudit")
        await self._publish(key, _seq_xml("审计流程"))
        started = await self.http.post(
            _API,
            json={"definition_key": key, "business_type": "test_bill", "business_id": self.slug("biz_audit")},
            headers={"Idempotency-Key": self.slug("idem_audit")},
        )
        self.assert_no_error(started)
        instance_id = started.json()["data"]["id"]
        async with shared_session(shared_platform_url(), read_only=False) as session, session.begin():
            events = (await session.execute(select(SysOutbox))).scalars().all()
            match = [
                event
                for event in events
                if dict(event.payload).get("path") == "/wf/instances"
                and dict(event.payload).get("action") == "wf:approve"
                and instance_id
            ]
        assert match


class _DenyChecker(BasePermissionChecker):
    """权限拒绝检查器替身。"""

    auto_register = False

    def check(self, code: str) -> bool:
        del code
        return False


def _deny_checker(_request: object) -> BasePermissionChecker:
    return _DenyChecker()


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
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


class _FakeUow:
    """工作单元替身：提供 session 与空事务上下文（覆盖读回缺失分支）。"""

    session = SimpleNamespace()

    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield


class TestInstanceReadFallbacks(ServiceUnitCase):
    """实例读回 / 固定版本定义缺失的 60001 映射分支。"""

    async def test_start_summary_missing_row_raises_60001(self) -> None:
        async def missing_get(_repo: object, _instance_id: int) -> object:
            return None

        async def fixed_start(*_args: object, **_kwargs: object) -> ProcessInstance:
            return ProcessInstance(
                process_id="1",
                definition_key="def",
                business_type="test_bill",
                business_id="biz",
                current_node="first",
                status="running",
            )

        self.monkeypatch.setattr(WfInstanceRepository, "get", missing_get)
        proxy = ProcessInstanceStartRequest(definition_key="def", business_type="test_bill", business_id="biz")
        with pytest.raises(WorkflowDefinitionNotFoundError) as caught:
            await _start_and_read_summary(
                engine=cast("Any", SimpleNamespace(start=fixed_start)),
                uow=cast("Any", _FakeUow()),
                proxy=proxy,
                initiator_id=1,
                idempotency_key="idem",
            )
        assert caught.value.code == 60001
        assert cast("dict[str, object]", caught.value.data).get("reason") == "instance_not_found"

    async def test_detail_missing_process_raises_60001(self) -> None:
        async def existing_instance(_repo: object, _instance_id: int) -> object:
            return SimpleNamespace(
                id=1,
                process_id=2,
                definition_key="def",
                definition_version=1,
                business_type="test_bill",
                business_id="biz",
                initiator_id=1001,
                initiator_name="",
                status="running",
                current_node_id="",
                current_node_name="",
                started_at=utc_now(),
                ended_at=None,
                abnormal_reason=None,
            )

        async def missing_process(_repo: object, _process_id: int) -> object:
            return None

        self.monkeypatch.setattr(WfInstanceRepository, "get", existing_instance)
        self.monkeypatch.setattr(WfProcessRepository, "get", missing_process)
        with pytest.raises(WorkflowDefinitionNotFoundError) as caught:
            await get_process_instance(uow=cast("Any", _FakeUow()), instance_id=1)
        assert caught.value.code == 60001
        assert cast("dict[str, object]", caught.value.data).get("reason") == "definition_not_found"


class TestInstancePermissionWiring(ServiceUnitCase):
    """实例路由权限码绑定与拒绝响应。"""

    async def test_routes_carry_expected_permission_codes(self) -> None:
        expected = {
            ("POST", "/wf/instances"): "wf:approve",
            ("GET", "/wf/instances/{instance_id}"): "wf:query",
            ("POST", "/wf/instances/{instance_id}/withdraw"): "wf:approve",
            ("POST", "/wf/instances/{instance_id}/abort"): "wf:manage",
            ("POST", "/wf/instances/{instance_id}/resume"): "wf:manage",
            ("GET", "/wf/instances/{instance_id}/records"): "wf:query",
        }
        actual: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for route in instance_router.routes:
            assert isinstance(route, APIRoute)
            assert route.methods is not None
            codes = _route_permission_codes(route)
            for method in route.methods:
                actual.set((method, route.path), next(iter(codes)) if codes else "")
        assert dict(actual) == expected
        internal_paths = {route.path for route in internal_router.routes if isinstance(route, APIRoute)}
        assert internal_paths == {"/wf/internal/instances"}

    async def test_denied_permission_raises_30001(self) -> None:
        """权限校验拒绝时抛业务异常 30001 / 403。"""
        import bms_core.permission.base as permission_base

        dependency = None
        for route in instance_router.routes:
            if not isinstance(route, APIRoute) or route.path != "/wf/instances":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                if any(isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:approve" for cell in closure):
                    dependency = fn
                    break
            if dependency is not None:
                break
        assert dependency is not None
        self.monkeypatch.setattr(permission_base, "get_permission_checker", _deny_checker)
        request = cast("Any", SimpleNamespace(scope={"state": {}}))
        with pytest.raises(BizPermissionError) as caught:
            await dependency(request)
        assert caught.value.code == 30001
        assert caught.value.http_status == 403
