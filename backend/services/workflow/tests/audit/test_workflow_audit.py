"""工作流审批操作日志、字段级审计与权限校验（05_02；Kiwi 3595）。

覆盖：
- 全部 wf 路由权限码绑定（wf:query / wf:approve / wf:define / wf:manage）与内部路由审计动作标注；
- 关键写接口操作日志（定义保存 / 发布 / 下架 / 删除、内部实例启动、内部事件触发、模板导入、审批动作、
  撤回、转办、异常中止、表达式校验）的 action / module / 脱敏 / 超限不记参数；
- 字段级审计白名单五表（wf_process / wf_process_template / wf_instance / wf_task / wf_record）
  变更落 `sys.data.changed`，`engine_snapshot` / `variables` 脱敏、`comment` 截断、
  `updated_at` / `version` 不入账，未纳管三表不产生字段级审计。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from bms_core.audit.field_capture import install_field_audit, reset_capture_state, uninstall_field_audit
from bms_core.audit.tables import register_audited_tables, reset_audited_tables
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import (
    reset_current_tenant_id,
    reset_current_user_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.db.session import DbSession
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_workflow.domains.workflow.api import event as event_api
from bms_workflow.domains.workflow.api import expression as expression_api
from bms_workflow.domains.workflow.api import instance as instance_api
from bms_workflow.domains.workflow.api import process as process_api
from bms_workflow.domains.workflow.api import query as query_api
from bms_workflow.domains.workflow.api import service_task as service_task_api
from bms_workflow.domains.workflow.api import task as task_api
from bms_workflow.domains.workflow.api import template as template_api
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstanceNode
from bms_workflow.domains.workflow.models.task import WfTaskReminder
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.repositories.template import WfProcessTemplateRepository
from bms_workflow.main import AUDITED_TABLES_WORKFLOW
from tests_support.identity import create_user_row
from tests_support.service_cases import ServiceUnitCase, WorkflowCase, WorkflowDbCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url
from tests_support.system_init import database_url

pytestmark = pytest.mark.kiwi_id(3595)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'

_FIELD_AUDIT_TABLES: ConcurrentStableList[str] = ConcurrentStableList(
    ("wf_process", "wf_process_template", "wf_instance", "wf_task", "wf_record")
)
_EXCLUDED_AUDIT_TABLES: ConcurrentStableList[str] = ConcurrentStableList(
    ("wf_instance_node", "wf_event_wait", "wf_task_reminder")
)

_PUBLIC_PERMISSIONS: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict(
    {
        ("GET", "/wf/processes"): "wf:query",
        ("POST", "/wf/processes"): "wf:define",
        ("POST", "/wf/processes/{definition_key}/deploy"): "wf:define",
        ("GET", "/wf/processes/{definition_key}"): "wf:query",
        ("GET", "/wf/processes/{definition_key}/versions"): "wf:query",
        ("POST", "/wf/processes/{definition_key}/versions/{definition_version}/offline"): "wf:define",
        ("DELETE", "/wf/processes/{definition_key}/versions/{definition_version}"): "wf:define",
        ("GET", "/wf/process-templates"): "wf:query",
        ("GET", "/wf/process-templates/{template_id}"): "wf:query",
        ("POST", "/wf/instances"): "wf:approve",
        ("GET", "/wf/instances/{instance_id}"): "wf:query",
        ("POST", "/wf/instances/{instance_id}/withdraw"): "wf:approve",
        ("POST", "/wf/instances/{instance_id}/abort"): "wf:manage",
        ("POST", "/wf/instances/{instance_id}/resume"): "wf:manage",
        ("GET", "/wf/instances/{instance_id}/records"): "wf:query",
        ("GET", "/wf/instances"): "wf:query",
        ("GET", "/wf/instances/mine"): "wf:query",
        ("GET", "/wf/tasks/todo"): "wf:query",
        ("GET", "/wf/tasks/done"): "wf:query",
        ("POST", "/wf/tasks/{task_id}/approve"): "wf:approve",
        ("POST", "/wf/tasks/{task_id}/transfer"): "wf:approve",
        ("POST", "/wf/expressions/validate"): "wf:define",
        ("POST", "/wf/expressions/context"): "wf:define",
        ("GET", "/wf/service-task-handlers"): "wf:query",
    }
)
"""全部工作流对外路由的权限码绑定（精确集合）。"""

_INTERNAL_AUDIT_MARKERS: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict(
    {
        ("POST", "/wf/internal/instances"): "mark_approve_audit_action",
        ("POST", "/wf/internal/events/trigger"): "mark_approve_audit_action",
        ("POST", "/wf/internal/process-templates/import"): "mark_define_audit_action",
    }
)
"""内部服务身份写路由的显式审计动作标注依赖。"""

_INTERNAL_READ_ROUTES: ConcurrentStableSet[tuple[str, str]] = ConcurrentStableSet(
    {("GET", "/wf/internal/todo-count"), ("GET", "/wf/internal/instances")}
)
"""内部只读路由（无权限码、无操作审计动作标注）。"""


def _seq_xml(name: str = "审计流程") -> str:
    """单用户任务流程（当前测试用户 1001 为审批人）。"""
    return (
        _HEAD + f'<bpmn:process id="p_audit" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="审批节点"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _walk_calls(dependant: Any) -> ConcurrentStableList[str]:
    """递归收集路由依赖里的调用函数名（含路由本身、不含嵌套参数类型）。"""
    names: ConcurrentStableList[str] = ConcurrentStableList()
    stack = [dependant]
    while stack:
        item = stack.pop()
        call = getattr(item, "call", None)
        if callable(call):
            names.add(str(getattr(call, "__name__", "")))
        stack.extend(getattr(item, "dependencies", []) or [])
    return names


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """递归取路由依赖中 `require_permission` 闭包的权限码（wf:*）。"""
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


class TestWorkflowPermissionWiring(ServiceUnitCase):
    """全部工作流路由权限码绑定与内部路由审计动作标注。"""

    async def test_all_routes_carry_expected_permissions_and_audit_marker(self) -> None:
        """对外路由挂四权限码之一；内部服务身份写路由无权限码但挂显式审计动作依赖。"""
        routers = (
            process_api.router,
            template_api.router,
            template_api.internal_router,
            instance_api.router,
            instance_api.internal_router,
            query_api.router,
            query_api.business_router,
            query_api.internal_router,
            task_api.router,
            expression_api.router,
            service_task_api.router,
            event_api.internal_router,
        )
        public_seen: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        internal_seen: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        for router in routers:
            for route in router.routes:
                assert isinstance(route, APIRoute)
                assert route.methods is not None
                codes = _route_permission_codes(route)
                calls = _walk_calls(route.dependant)
                for method in route.methods:
                    if (method, route.path) in _INTERNAL_READ_ROUTES:
                        assert not codes
                        continue
                    if (
                        route in (instance_api.internal_router.routes)
                        or route in (template_api.internal_router.routes)
                        or route in (event_api.internal_router.routes)
                    ):
                        assert not codes
                        expected_marker = _INTERNAL_AUDIT_MARKERS.get((method, route.path))
                        assert expected_marker is not None
                        assert expected_marker in calls
                        internal_seen.add((method, route.path))
                    else:
                        assert len(codes) == 1
                        public_seen.set((method, route.path), next(iter(codes)))
        assert dict(public_seen) == dict(_PUBLIC_PERMISSIONS)
        assert set(internal_seen) == set(_INTERNAL_AUDIT_MARKERS)


class TestWorkflowAudit(WorkflowCase):
    """系统宿主真实服务：操作日志、字段级审计与脱敏 / 截断链路。"""

    async def _operation_events(self) -> ConcurrentStableList[SysOutbox]:
        """取最近操作日志事件（平台服务库发件箱）。"""
        async with shared_session(shared_platform_url(), read_only=False) as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.event_type == "sys.operation.logged")
                        .order_by(SysOutbox.id.desc())
                        .limit(3000)
                    )
                )
                .scalars()
                .all()
            )
        return ConcurrentStableList(rows)

    async def _field_events(self) -> ConcurrentStableList[SysOutbox]:
        """取最近字段级审计事件（workflow 租户库发件箱）。"""
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.event_type == "sys.data.changed")
                        .order_by(SysOutbox.id.desc())
                        .limit(3000)
                    )
                )
                .scalars()
                .all()
            )
        return ConcurrentStableList(rows)

    async def _wait_operations(
        self, matchers: ConcurrentStableList[tuple[Any, str]]
    ) -> ConcurrentStableList[SysOutbox]:
        """轮询操作日志直到全部期望事件可见（操作审计在响应收尾写入，存在短暂可见延迟）。"""
        operations = await self._operation_events()
        last_missing = "未知"
        for _ in range(25):
            missing = [label for matcher, label in matchers if not any(matcher(event) for event in operations)]
            if not missing:
                return operations
            last_missing = missing[0]
            operations = await self._operation_events()
        raise AssertionError(f"缺操作日志：{last_missing}")

    @staticmethod
    def _op_matches(probe: str, path: str, action: str, method: str = "POST") -> Any:
        """构造操作日志过滤函数（按路径 / 动作 / 方法 / 参数或查询串探针精确匹配）。"""

        def _match(event: SysOutbox) -> bool:
            payload = ConcurrentStableDict(dict(event.payload))
            if (
                payload.get("path") != path
                or payload.get("action") != action
                or payload.get("method") != method
                or payload.get("module") != "wf"
            ):
                return False
            if probe in str(payload.get("params", "")):
                return True
            query = str(payload.get("query", ""))
            if not query:
                return False
            try:
                loaded: object = json.loads(query)
            except ValueError:
                return False
            return isinstance(loaded, dict) and cast("dict[str, object]", loaded).get("probe") == probe

        return _match

    @staticmethod
    def _field_values(events: ConcurrentStableList[SysOutbox], table: str, field: str) -> ConcurrentStableList[str]:
        """取某表某字段按时间倒序的字段级审计新值（不含为空项）。"""
        values: ConcurrentStableList[str] = ConcurrentStableList()
        for event in events:
            payload = dict(event.payload)
            if payload.get("table") == table and payload.get("field") == field and payload.get("new_value") is not None:
                values.add(str(payload.get("new_value")))
        return values

    @staticmethod
    def _field_values_for(
        events: ConcurrentStableList[SysOutbox], table: str, model_id: int, field: str
    ) -> ConcurrentStableList[str]:
        """取某表某记录某字段的全部字段级审计新值（用于 ORM 更新路径）。"""
        values: ConcurrentStableList[str] = ConcurrentStableList()
        for event in events:
            payload = dict(event.payload)
            if (
                payload.get("table") == table
                and str(payload.get("model_id")) == str(model_id)
                and payload.get("field") == field
                and payload.get("new_value") is not None
            ):
                values.add(str(payload.get("new_value")))
        return values

    async def test_define_template_internal_and_operation_logs(self) -> None:
        """定义保存 / 发布 / 下架 / 删除、模板导入、内部启动与事件触发落操作日志与字段审计。"""
        key = self.slug("audit_def")
        saved = await self.http.post(
            _PROCESSES,
            json={"definition_key": key, "bpmn_xml": _seq_xml(key)},
            params={"probe": self.slug("probe_save")},
        )
        self.assert_no_error(saved)
        saved_id = int(saved.json()["data"]["id"])
        deploy_probe = self.slug("probe_deploy")
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy", params={"probe": deploy_probe})
        self.assert_no_error(deployed)
        offline_probe = self.slug("probe_offline")
        offline = await self.http.post(
            f"{_PROCESSES}/{key}/versions/1/offline",
            params={"probe": offline_probe},
        )
        self.assert_no_error(offline)
        delete_probe = self.slug("probe_delete")
        deleted = await self.http.delete(
            f"{_PROCESSES}/{key}/versions/1",
            params={"probe": delete_probe},
        )
        self.assert_no_error(deleted)

        oversized_probe = self.slug("probe_big")
        oversized = await self.http.post(
            _PROCESSES,
            json={"definition_key": self.slug("big_def"), "bpmn_xml": "x" * 9000},
            params={"probe": oversized_probe},
        )
        assert oversized.json()["code"] == 60006

        provider = "biz"
        tpl_key = self.slug("audit_tpl")
        async with service_http("workflow", provider, domains=("workflow",)) as client:
            imported = await client.post(
                "/api/v1/wf/internal/process-templates/import",
                json={
                    "template_key": tpl_key,
                    "template_version": "1.0.0",
                    "bpmn_xml": _seq_xml(tpl_key),
                },
            )
            self.assert_no_error(imported)
            assert int(imported.json()["data"]["id"]) > 0
            started = await client.post(
                "/api/v1/wf/internal/instances",
                json={
                    "definition_key": tpl_key,
                    "business_type": "audit_bill",
                    "business_id": tpl_key,
                    "initiator_id": "1001",
                },
                headers={"Idempotency-Key": self.slug("internal_idem")},
            )
            self.assert_no_error(started)
            instance_id = int(started.json()["data"]["id"])
            assert instance_id > 0
            triggered = await client.post(
                "/api/v1/wf/internal/events/trigger",
                json={
                    "event_type": "message",
                    "event_name": self.slug("no_wait"),
                    "business_type": "audit_bill",
                    "business_id": self.slug("no_biz"),
                },
                headers={"Idempotency-Key": self.slug("trigger_idem")},
            )
            self.assert_no_error(triggered)

        validation_probe = self.slug("probe_expr")
        validated = await self.http.post(
            f"{_API}/expressions/validate",
            json={"expression": "1 == 1", "kind": "condition", "definition_key": tpl_key},
            params={"probe": validation_probe},
        )
        self.assert_no_error(validated)

        operations = await self._wait_operations(
            ConcurrentStableList(
                (
                    (self._op_matches(key, "/wf/processes", "wf:define"), "定义保存"),
                    (self._op_matches(deploy_probe, "/wf/processes/{definition_key}/deploy", "wf:define"), "定义发布"),
                    (
                        self._op_matches(
                            offline_probe,
                            "/wf/processes/{definition_key}/versions/{definition_version}/offline",
                            "wf:define",
                        ),
                        "定义下架",
                    ),
                    (
                        self._op_matches(
                            delete_probe,
                            "/wf/processes/{definition_key}/versions/{definition_version}",
                            "wf:define",
                            method="DELETE",
                        ),
                        "定义删除",
                    ),
                    (
                        self._op_matches(
                            tpl_key,
                            "/wf/internal/process-templates/import",
                            "wf:define",
                        ),
                        "模板导入",
                    ),
                    (
                        self._op_matches(tpl_key, "/wf/internal/instances", "wf:approve"),
                        "内部实例启动",
                    ),
                    (
                        self._op_matches(
                            str(json.loads(triggered.text)["data"]["event_name"]),
                            "/wf/internal/events/trigger",
                            "wf:approve",
                        ),
                        "内部事件触发",
                    ),
                    (self._op_matches(validation_probe, "/wf/expressions/validate", "wf:define"), "表达式校验"),
                    (self._op_matches(oversized_probe, "/wf/processes", "wf:define"), "超限保存"),
                )
            )
        )
        oversized_events = [
            event for event in operations if self._op_matches(oversized_probe, "/wf/processes", "wf:define")(event)
        ]
        assert oversized_events
        assert "params" not in dict(oversized_events[0].payload)
        assert str(oversized_probe) in str(dict(oversized_events[0].payload).get("query", ""))

        field_events = await self._field_events()
        status_values = self._field_values_for(field_events, "wf_process", saved_id, "status")
        assert "published" in status_values
        assert self._field_values_for(field_events, "wf_process", saved_id, "published_at")
        assert self._field_values_for(field_events, "wf_instance", instance_id, "current_node_id") == ["first"]
        assert self._field_values_for(field_events, "wf_instance", instance_id, "engine_snapshot") == ["***"]
        for event in field_events:
            payload = dict(event.payload)
            assert payload.get("field") not in {"updated_at", "version"}
            assert payload.get("table") not in _EXCLUDED_AUDIT_TABLES

    async def test_action_logs_masking_truncation_and_field_audit(self) -> None:
        """审批动作 / 撤回 / 转办 / 异常中止 / 评论截断 / engine_snapshot 与 variables 脱敏。"""
        key = self.slug("audit_act")
        published = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": _seq_xml("动作审计")})
        self.assert_no_error(published)
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

        start_probe = self.slug("probe_start")
        started = await self.http.post(
            _API + "/instances",
            json={
                "definition_key": key,
                "business_type": "audit_bill",
                "business_id": self.slug("biz_audit"),
                "variables": {"amount": 3, "vip": False},
            },
            headers={"Idempotency-Key": self.slug("idem_start")},
            params={"probe": start_probe},
        )
        self.assert_no_error(started)
        instance_id = int(started.json()["data"]["id"])
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            tasks = await WfTaskRepository(cast("DbSession", session)).list_pending_for_instance(instance_id)
        assert len(tasks) == 1
        task_id = int(tasks[0].id)

        long_comment = "审" * 2100
        approve_probe = self.slug("probe_approve")
        approved = await self.http.post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "approve", "comment": long_comment, "variables": {"note": "ok"}},
            headers={"Idempotency-Key": self.slug("idem_approve")},
            params={"probe": approve_probe},
        )
        self.assert_no_error(approved)

        # 撤回：第二个实例，发起人本人撤回
        started2 = await self.http.post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "audit_bill", "business_id": self.slug("biz_withdraw")},
            headers={"Idempotency-Key": self.slug("idem_start2")},
            params={"probe": self.slug("probe_start2")},
        )
        self.assert_no_error(started2)
        withdraw_id = int(started2.json()["data"]["id"])
        withdraw_probe = self.slug("probe_withdraw")
        withdrawn = await self.http.post(
            f"{_API}/instances/{withdraw_id}/withdraw",
            json={"comment": "撤回"},
            headers={"Idempotency-Key": self.slug("idem_withdraw")},
            params={"probe": withdraw_probe},
        )
        self.assert_no_error(withdrawn)

        # 转办：第三个实例，创建目标用户后转办
        started3 = await self.http.post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "audit_bill", "business_id": self.slug("biz_transfer")},
            headers={"Idempotency-Key": self.slug("idem_start3")},
            params={"probe": self.slug("probe_start3")},
        )
        self.assert_no_error(started3)
        transfer_instance_id = int(started3.json()["data"]["id"])
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            transfer_task_id = int(
                (await WfTaskRepository(cast("DbSession", session)).list_pending_for_instance(transfer_instance_id))[
                    0
                ].id
            )
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session:
            target = await create_user_row(
                cast("DbSession", session),
                username=self.slug("audit_target"),
                name="审计目标",
                status="enabled",
            )
            target_id = int(target.id)
        transfer_probe = self.slug("probe_transfer")
        transferred = await self.http.post(
            f"{_API}/tasks/{transfer_task_id}/transfer",
            json={"target_user_id": str(target_id), "comment": "转办"},
            headers={"Idempotency-Key": self.slug("idem_transfer")},
            params={"probe": transfer_probe},
        )
        self.assert_no_error(transferred)

        # 异常中止：第四个实例，直接置异常后调管理端点
        started4 = await self.http.post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "audit_bill", "business_id": self.slug("biz_abort")},
            headers={"Idempotency-Key": self.slug("idem_start4")},
            params={"probe": self.slug("probe_start4")},
        )
        self.assert_no_error(started4)
        abort_id = int(started4.json()["data"]["id"])
        async with shared_session(shared_tenant_url(), read_only=False) as session, session.begin():
            await WfInstanceRepository(cast("DbSession", session)).update(
                abort_id, status="abnormal", abnormal_reason="engine_error: 审计"
            )
        abort_probe = self.slug("probe_abort")
        aborted = await self.http.post(
            f"{_API}/instances/{abort_id}/abort",
            json={"comment": "中止"},
            headers={"Idempotency-Key": self.slug("idem_abort")},
            params={"probe": abort_probe},
        )
        self.assert_no_error(aborted)

        operations = await self._wait_operations(
            ConcurrentStableList(
                (
                    (self._op_matches(start_probe, "/wf/instances", "wf:approve"), "管理端启动"),
                    (self._op_matches(approve_probe, "/wf/tasks/{task_id}/approve", "wf:approve"), "审批动作"),
                    (
                        self._op_matches(withdraw_probe, "/wf/instances/{instance_id}/withdraw", "wf:approve"),
                        "实例撤回",
                    ),
                    (self._op_matches(transfer_probe, "/wf/tasks/{task_id}/transfer", "wf:approve"), "任务转办"),
                    (self._op_matches(abort_probe, "/wf/instances/{instance_id}/abort", "wf:manage"), "异常中止"),
                )
            )
        )

        start_event = next(
            event for event in operations if self._op_matches(start_probe, "/wf/instances", "wf:approve")(event)
        )
        start_params = json.loads(str(dict(start_event.payload)["params"]))
        assert start_params["variables"] == "***"
        approve_event = next(
            event
            for event in operations
            if self._op_matches(approve_probe, "/wf/tasks/{task_id}/approve", "wf:approve")(event)
        )
        approve_params = json.loads(str(dict(approve_event.payload)["params"]))
        assert approve_params["variables"] == "***"

        field_events = await self._field_events()
        assert self._field_values_for(field_events, "wf_instance", instance_id, "current_node_id") == ["first"]
        assert self._field_values_for(field_events, "wf_instance", instance_id, "engine_snapshot") == ["***"]
        for event in field_events:
            payload = dict(event.payload)
            assert payload.get("table") not in _EXCLUDED_AUDIT_TABLES
            assert payload.get("field") not in {"updated_at", "version"}


class TestWorkflowFieldAuditCapture(WorkflowDbCase):
    """进程内字段级审计捕获：五表白名单、脱敏 / 截断与未纳管三表排除（不依赖服务宿主去重状态）。"""

    @staticmethod
    def _field_values_for(
        events: ConcurrentStableList[SysOutbox], table: str, model_id: int, field: str
    ) -> ConcurrentStableList[str]:
        """取某表某记录某字段的全部字段级审计新值。"""
        values: ConcurrentStableList[str] = ConcurrentStableList()
        for event in events:
            payload = dict(event.payload)
            if (
                payload.get("table") == table
                and str(payload.get("model_id")) == str(model_id)
                and payload.get("field") == field
                and payload.get("new_value") is not None
            ):
                values.add(str(payload.get("new_value")))
        return values

    @staticmethod
    def _field_values_any(events: ConcurrentStableList[SysOutbox], table: str, field: str) -> ConcurrentStableList[str]:
        """取某表某字段（不限记录主键；新增行无 model_id）的全部字段级审计新值。"""
        values: ConcurrentStableList[str] = ConcurrentStableList()
        for event in events:
            payload = dict(event.payload)
            if payload.get("table") == table and payload.get("field") == field and payload.get("new_value") is not None:
                values.add(str(payload.get("new_value")))
        return values

    db_kind = "tenant"
    tenant_id: str = ""
    _tenant_token: Any = None
    _user_token: Any = None

    async def setup_layer(self) -> None:
        """挂真实字段捕获监听，登记 workflow 五表白名单并置租户 / 操作人上下文。"""
        await super().setup_layer()
        self.tenant_id = str(self.user_id())
        reset_capture_state()
        uninstall_field_audit()
        install_field_audit()
        register_audited_tables(AUDITED_TABLES_WORKFLOW)
        self._tenant_token = set_current_tenant_id(self.tenant_id)
        self._user_token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        """卸载监听、清空去重键与产品白名单登记、复位上下文。"""
        uninstall_field_audit()
        reset_capture_state()
        reset_audited_tables()
        if self._user_token is not None:
            reset_current_user_id(self._user_token)
        if self._tenant_token is not None:
            reset_current_tenant_id(self._tenant_token)
        await super().cleanup_layer()

    async def test_five_tables_masking_truncation_and_excluded_tables(self) -> None:
        """五表 ORM 写入均入发件箱；engine_snapshot / variables 掩码、comment / bpmn_xml 截断；三表不入账。"""
        assert list(AUDITED_TABLES_WORKFLOW) == list(_FIELD_AUDIT_TABLES)
        session = cast("DbSession", self.db)
        now = utc_now()
        key = self.slug("wf_proc")
        process = await WfProcessRepository(session).create(
            definition_key=key,
            name="审计流程",
            bpmn_xml="<bpmn />",
            definition_version=1,
            status="draft",
        )
        await self.db.commit()
        long_xml = "x" * 2500
        updated_process = await WfProcessRepository(session).update(
            int(process.id), status="published", bpmn_xml=long_xml
        )
        assert updated_process is not None
        tpl_probe = self.slug("tpl_err")
        template = await WfProcessTemplateRepository(session).create(
            product_key=self.slug("prov"),
            template_key=self.slug("tpl"),
            template_version="1.0.0",
            definition_key=key,
            name="审计模板",
            content_hash="a" * 64,
            import_status="failed",
            process_id=None,
            imported_version=None,
            error_message="待重试",
            imported_at=now,
        )
        await self.db.commit()
        updated_template = await WfProcessTemplateRepository(session).update(int(template.id), error_message=tpl_probe)
        assert updated_template is not None
        instance = await WfInstanceRepository(session).create(
            process_id=int(process.id),
            definition_key=key,
            definition_version=1,
            business_type="audit_bill",
            business_id=self.slug("biz"),
            initiator_id=self.user_id(),
            initiator_name="",
            current_node_id="",
            current_node_name="",
            status="running",
            snapshot_version=1,
            engine_snapshot=ConcurrentStableDict(),
            abnormal_reason=None,
            idempotency_key=self.slug("idem"),
            started_at=now,
            ended_at=None,
        )
        await self.db.commit()
        updated_instance = await WfInstanceRepository(session).update(
            int(instance.id),
            status="abnormal",
            abnormal_reason=self.slug("inst_err"),
            engine_snapshot={"token": "secret-value"},
        )
        assert updated_instance is not None
        task = await WfTaskRepository(session).create(
            instance_id=int(instance.id),
            node_instance_id=int(process.id),
            node_id="n1",
            node_name="审批节点",
            assignee_id=self.user_id(),
            assignee_name="审批人",
            status="pending",
            deadline=None,
            completed_at=None,
        )
        await self.db.commit()
        task_probe = self.slug("task_mark")
        updated_task = await WfTaskRepository(session).update(int(task.id), status="done", assignee_name=task_probe)
        assert updated_task is not None
        long_comment = "审" * 2100
        record = await WfRecordRepository(session).create(
            instance_id=int(instance.id),
            task_id=int(task.id),
            node_instance_id=int(process.id),
            node_id="n1",
            node_name="审批节点",
            assignee_id=self.user_id(),
            assignee_name="审批人",
            action="approve",
            comment=long_comment,
            attachments=ConcurrentStableList(),
            target_node_id=None,
            transfer_to_id=None,
            transfer_to_name=None,
            target_task_id=None,
            variables=ConcurrentStableDict({"note": "secret"}),
            idempotency_key=self.slug("rec_idem"),
        )
        assert int(record.id) > 0
        await self.db.commit()
        self.db.add_all(
            [
                WfInstanceNode(
                    instance_id=int(instance.id),
                    node_id="n1",
                    node_type="userTask",
                    sequence_no=1,
                    entered_at=now,
                ),
                WfEventWait(
                    instance_id=int(instance.id),
                    node_instance_id=int(process.id),
                    node_id="ev1",
                    event_type="timer",
                ),
                WfTaskReminder(
                    task_id=int(task.id),
                    instance_id=int(instance.id),
                    reminder_key=self.slug("reminder"),
                ),
            ]
        )
        await self.db.commit()

        rows = (
            (
                await self.db.execute(
                    select(SysOutbox)
                    .where(
                        SysOutbox.event_type == "sys.data.changed",
                        SysOutbox.tenant_id == int(self.tenant_id),
                    )
                    .order_by(SysOutbox.id)
                )
            )
            .scalars()
            .all()
        )
        events: ConcurrentStableList[SysOutbox] = ConcurrentStableList(rows)
        assert {dict(row.payload).get("table") for row in events} == set(_FIELD_AUDIT_TABLES)
        assert self._field_values_for(events, "wf_process", int(process.id), "status") == ["published"]
        assert self._field_values_for(events, "wf_process", int(process.id), "bpmn_xml") == [
            "x" * 2000 + "…(truncated)"
        ]
        assert key in self._field_values_any(events, "wf_process", "definition_key")
        assert self._field_values_for(events, "wf_process_template", int(template.id), "error_message") == [tpl_probe]
        assert self._field_values_for(events, "wf_instance", int(instance.id), "status") == ["abnormal"]
        assert self._field_values_for(events, "wf_instance", int(instance.id), "engine_snapshot") == ["***"]
        assert self._field_values_for(events, "wf_task", int(task.id), "status") == ["done"]
        assert self._field_values_for(events, "wf_task", int(task.id), "assignee_name") == [task_probe]
        assert self._field_values_any(events, "wf_record", "comment") == ["审" * 2000 + "…(truncated)"]
        assert self._field_values_any(events, "wf_record", "variables") == ["***"]
        for event in events:
            payload = dict(event.payload)
            assert payload.get("table") not in _EXCLUDED_AUDIT_TABLES
            assert payload.get("field") not in {"updated_at", "version"}
