"""既有内部端点能力鉴权与审计路由映射（Kiwi 3608，05_03）。

覆盖：
- 内部实例启动 / 模板导入 / 事件触发 / 按业务反查 / 待办计数的能力依赖与审计动作标注：
  读能力无权限码、写能力挂对应审计动作标注、待办计数保留能力加 platform 白名单；旧纯服务身份辅助已移除；
- 真实系统宿主：三条内部写端点与反查对未授权消费方 / 网关票据 / 未声明业务域返回 `403 + 30001`，
  对无凭证 / 用户令牌 / 空主体返回 `401 + 20001`；已授权产品服务身份成功；`todo-count` 平台白名单放行、
  未授权消费方拒绝。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_workflow.capabilities import (
    CAPABILITY_WORKFLOW_EVENT_TRIGGER,
    CAPABILITY_WORKFLOW_INSTANCE_QUERY,
    CAPABILITY_WORKFLOW_INSTANCE_START,
    CAPABILITY_WORKFLOW_TEMPLATE_IMPORT,
    CAPABILITY_WORKFLOW_TODO_COUNT,
)
from bms_workflow.domains.workflow.api import action_support as action_support_api
from bms_workflow.domains.workflow.api import event as event_api
from bms_workflow.domains.workflow.api import instance as instance_api
from bms_workflow.domains.workflow.api import query as query_api
from bms_workflow.domains.workflow.api import template as template_api
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3608)

_API = "/api/v1/wf"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _single_xml(name: str = "鉴权流程") -> str:
    """单用户任务通用流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_auth_flow" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _find_route(routes: Any, method: str, path: str) -> APIRoute:
    """按方法与路径取路由对象。

    Args:
        routes: 路由序列。
        method: HTTP 方法。
        path: 路由路径（不含统一挂载前缀）。

    Returns:
        APIRoute: 命中的路由。
    """
    for route in routes:
        if isinstance(route, APIRoute) and route.path == path and route.methods is not None and method in route.methods:
            return route
    raise AssertionError(f"未找到路由：{method} {path}")


def _dependant_tokens(dependant: Any) -> tuple[ConcurrentStableSet[str], ConcurrentStableList[str]]:
    """递归收集依赖闭包中的字符串常量与调用函数名。

    Args:
        dependant: 路由 `Dependant`。

    Returns:
        tuple:（字符串常量集合、调用函数名列表）。
    """
    strings: ConcurrentStableSet[str] = ConcurrentStableSet()
    calls: ConcurrentStableList[str] = ConcurrentStableList()
    stack: ConcurrentStableList[Any] = ConcurrentStableList((dependant,))
    while stack:
        item = stack.pop()
        call = getattr(item, "call", None)
        if callable(call):
            calls.add(str(getattr(call, "__name__", "")))
        closure = getattr(call, "__closure__", None)
        if closure is not None:
            for cell in closure:
                try:
                    value: Any = cell.cell_contents
                except ValueError:  # pragma: no cover - 空闭包单元不携带常量
                    continue
                if isinstance(value, str):
                    strings.add(value)
                elif isinstance(value, tuple):
                    for member in value:
                        if isinstance(member, str):
                            strings.add(member)
        nested = getattr(item, "dependencies", None)
        if nested is not None:
            stack.update(nested)
    return strings, calls


class TestInternalCapabilityRouteWiring(ServiceUnitCase):
    """内部路由能力依赖与审计动作标注的结构断言。"""

    async def test_internal_routes_carry_expected_capability_and_audit_markers(self) -> None:
        """五条内部路由的能力名、权限码缺失、审计动作标注与旧辅助移除。"""
        business_route = _find_route(query_api.business_router.routes, "GET", "/wf/internal/instances")
        strings, calls = _dependant_tokens(business_route.dependant)
        assert CAPABILITY_WORKFLOW_INSTANCE_QUERY in strings
        assert not any(code.startswith("wf:") for code in strings)
        assert "mark_approve_audit_action" not in calls
        assert "mark_define_audit_action" not in calls

        start_route = _find_route(instance_api.internal_router.routes, "POST", "/wf/internal/instances")
        strings, calls = _dependant_tokens(start_route.dependant)
        assert CAPABILITY_WORKFLOW_INSTANCE_START in strings
        assert "mark_approve_audit_action" in calls
        assert not any(code.startswith("wf:") for code in strings)

        import_route = _find_route(template_api.internal_router.routes, "POST", "/wf/internal/process-templates/import")
        strings, calls = _dependant_tokens(import_route.dependant)
        assert CAPABILITY_WORKFLOW_TEMPLATE_IMPORT in strings
        assert "mark_define_audit_action" in calls
        assert "require_service" not in calls
        assert not any(code.startswith("wf:") for code in strings)

        trigger_route = _find_route(event_api.internal_router.routes, "POST", "/wf/internal/events/trigger")
        strings, calls = _dependant_tokens(trigger_route.dependant)
        assert CAPABILITY_WORKFLOW_EVENT_TRIGGER in strings
        assert "mark_approve_audit_action" in calls
        assert "verify_internal_service_caller" not in calls
        assert not any(code.startswith("wf:") for code in strings)

        count_route = _find_route(query_api.internal_router.routes, "GET", "/wf/internal/todo-count")
        strings, calls = _dependant_tokens(count_route.dependant)
        assert CAPABILITY_WORKFLOW_TODO_COUNT in strings
        assert "platform" in strings
        assert not any(code.startswith("wf:") for code in strings)

        assert not hasattr(action_support_api, "verify_internal_service_caller")
        assert not hasattr(instance_api, "_verify_service_caller")
        assert not hasattr(event_api, "verify_internal_service_caller")


class TestInternalCapabilityAuthHttp(WorkflowCase):
    """系统宿主真实服务：既有内部端点的能力鉴权矩阵。"""

    async def _publish(self, key: str) -> None:
        """保存并发布单节点流程。"""
        saved = await self.http.post(
            _API + "/processes",
            json={"definition_key": key, "bpmn_xml": _single_xml()},
        )
        self.assert_no_error(saved)
        deployed = await self.http.post(f"{_API}/processes/{key}/deploy")
        self.assert_no_error(deployed)

    async def test_internal_write_endpoints_capability_matrix(self) -> None:
        """启动 / 模板导入 / 事件触发：授权消费方成功；未授权 / 网关 / 无域 403；无凭证 / 用户 / 空主体 401。"""
        key = self.slug("auth_flow")
        await self._publish(key)
        start_body = {
            "definition_key": key,
            "business_type": "generic_document",
            "business_id": self.slug("auth_doc"),
            "initiator_id": "1001",
        }
        template_body = {
            "template_key": self.slug("auth_tpl"),
            "template_version": "1.0.0",
            "bpmn_xml": _single_xml(),
        }
        trigger_body = {"event_type": "signal", "event_name": self.slug("auth_sig")}
        cases: Any = (
            ("/api/v1/wf/internal/instances", start_body),
            ("/api/v1/wf/internal/process-templates/import", template_body),
            ("/api/v1/wf/internal/events/trigger", trigger_body),
        )
        for index, case in enumerate(cases):
            path = str(case[0])
            body = case[1]
            idem = {"Idempotency-Key": self.slug(f"idem_auth_{index}")}
            async with service_http("workflow", "biz", domains=("workflow",)) as client:
                allowed = await client.post(path, json=body, headers=idem)
            self.assert_no_error(allowed)

            async with service_http("workflow", "identity", domains=("workflow",)) as client:
                unauthorized = await client.post(path, json=body, headers=idem)
            assert unauthorized.status_code == 403
            assert unauthorized.json()["code"] == 30001

            async with service_http("workflow", "gateway", domains=("workflow",)) as client:
                gateway = await client.post(path, json=body, headers=idem)
            assert gateway.status_code == 403
            assert gateway.json()["code"] == 30001

            async with service_http("workflow", "biz") as client:
                no_domain = await client.post(path, json=body, headers=idem)
            assert no_domain.status_code == 403
            assert no_domain.json()["code"] == 30001

            async with service_http("workflow", "", domains=("workflow",)) as client:
                empty = await client.post(path, json=body, headers=idem)
            assert empty.status_code == 401
            assert empty.json()["code"] == 20001

            user_token = await self.http.post(path, json=body, headers=idem)
            assert user_token.status_code == 401
            no_token = await self.http.post(
                path,
                json=body,
                headers={"Authorization": "", "Idempotency-Key": self.slug(f"idem_none_{index}")},
            )
            assert no_token.status_code == 401

    async def test_todo_count_capability_and_platform_whitelist(self) -> None:
        """待办计数：platform 白名单放行；其他服务须能力分配（biz 未授权拒绝）；非法主体拒绝。"""
        path = "/api/v1/wf/internal/todo-count"
        params = {"user_id": 1001}
        async with service_http("workflow", "platform") as client:
            allowed = await client.get(path, params=params)
        self.assert_no_error(allowed)
        assert allowed.json()["data"]["count"] >= 0

        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            unauthorized = await client.get(path, params=params)
        assert unauthorized.status_code == 403
        assert unauthorized.json()["code"] == 30001

        async with service_http("workflow", "gateway", domains=("workflow",)) as client:
            gateway = await client.get(path, params=params)
        assert gateway.status_code == 403
        assert gateway.json()["code"] == 30001

        async with service_http("workflow", "", domains=("workflow",)) as client:
            empty = await client.get(path, params=params)
        assert empty.status_code == 401
        assert empty.json()["code"] == 20001

        user_token = await self.http.get(path, params=params)
        assert user_token.status_code == 401
        no_token = await self.http.get(path, params=params, headers={"Authorization": ""})
        assert no_token.status_code == 401

    async def test_business_query_requires_capability(self) -> None:
        """按业务反查仅已授权消费方可通过（结构性验证路由挂载到服务路由聚合）。"""
        path = "/api/v1/wf/internal/instances"
        params = {"business_type": "generic_document", "business_id": self.slug("auth_query_doc")}
        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            allowed = await client.get(path, params=params)
        self.assert_no_error(allowed)
        assert allowed.json()["data"]["total"] == 0  # premise: own-data 查询业务键由本用例命名空间派生
        async with service_http("workflow", "identity", domains=("workflow",)) as client:
            unauthorized = await client.get(path, params=params)
        assert unauthorized.status_code == 403
        assert unauthorized.json()["code"] == 30001
