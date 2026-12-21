"""产品接入通用端到端样例与幂等消费（Kiwi 3607，05_03）。

覆盖：
- 已授权产品服务身份（biz 且携带 workflow 域声明）经能力契约导入通用模板 → 内部启动实例
  （通用 `business_type + business_id`，不含产品业务模板与业务字面量）→ 管理端审批推进到结束 →
  从发件箱读取 `wf.*` 事件并逐条按事件契约校验载荷 → 模拟重复投递按事件标识幂等消费不重复改单 →
  经内部反查端点核对 `status=finished`、`ended_at` 与流程定义结果；
- 驳回终止链路：`wf.instance.rejected` 载荷校验与反查 `status=rejected`、`ended_at` 结果。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.models.outbox import SysOutbox
from tests_support.service_cases import WorkflowCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3607)

_API = "/api/v1/wf"
_INTERNAL_INSTANCES = _API + "/internal/instances"
_TEMPLATE_IMPORT = _API + "/internal/process-templates/import"
_TASKS_TODO = _API + "/tasks/todo"
_BUSINESS_TYPE = "generic_document"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _generic_xml(name: str = "通用单据审批") -> str:
    """通用单用户任务流程（审批人为测试用户 1001，无业务模板内容）。"""
    return (
        _HEAD + f'<bpmn:process id="p_generic_product" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class TestProductIntegrationFlow(WorkflowCase):
    """系统宿主真实服务：通用产品接入完整链路与幂等消费模拟。"""

    async def _wf_events(self, instance_id: int) -> ConcurrentStableList[SysOutbox]:
        """读取实例的 workflow 域发件箱事件（按写入顺序）。"""
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.aggregate_key == str(instance_id))
                        .order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
        return ConcurrentStableList(row for row in rows if str(row.event_type).startswith("wf."))

    @staticmethod
    def _assert_event_contract(row: SysOutbox) -> None:
        """断言发件箱事件载荷符合事件契约字段规格。"""
        contract = resolve_event_contract(str(row.event_type))
        assert contract is not None
        assert validate_event_payload(contract, row.payload) == []

    @staticmethod
    def _consume_idempotently(
        events: ConcurrentStableList[SysOutbox],
    ) -> tuple[ConcurrentStableDict[str, str], int, ConcurrentStableSet[str]]:
        """模拟产品侧消费：按事件标识去重，重复投递不重复更新业务单据状态。

        Args:
            events: 发给产品的信封序列（末尾可含重复投递）。

        Returns:
            tuple:（业务单据状态、实际生效次数、已消费事件标识集合）。
        """
        consumed: ConcurrentStableSet[str] = ConcurrentStableSet()
        doc_state: ConcurrentStableDict[str, str] = ConcurrentStableDict({"status": "pending"})
        applied = 0
        for row in events:
            event_id = str(row.event_id)
            if event_id in consumed:
                continue
            consumed.add(event_id)
            event_type = str(row.event_type)
            if event_type == "wf.instance.finished" and doc_state.get("status") != "finished":
                doc_state.set("status", "finished")
                applied += 1
            if event_type == "wf.instance.rejected" and doc_state.get("status") != "rejected":
                doc_state.set("status", "rejected")
                applied += 1
        return doc_state, applied, consumed

    async def _pending_task(self, business_id: str) -> Any:
        """取当前测试用户在该业务单据下的唯一待办。"""
        todo = await self.http.get(
            _TASKS_TODO,
            params={"business_type": _BUSINESS_TYPE, "business_id": business_id},
        )
        self.assert_no_error(todo)
        items: Any = todo.json()["data"]["list"]
        assert len(items) == 1
        return items[0]

    async def test_generic_product_flow_end_to_end(self) -> None:
        """导入通用模板 → 启动 → 审批通过 → 事件校验与幂等消费 → 反查结果；驳回结果链同验。"""
        register_platform_event_contracts()
        template_key = self.slug("generic_tpl")
        doc_ok = self.slug("doc_ok")
        doc_reject = self.slug("doc_rej")

        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            imported = await client.post(
                _TEMPLATE_IMPORT,
                json={
                    "template_key": template_key,
                    "template_version": "1.0.0",
                    "bpmn_xml": _generic_xml("通用单据审批"),
                },
            )
            self.assert_no_error(imported)
            imported_data: Any = imported.json()["data"]
            assert imported_data["outcome"] == "imported"
            assert imported_data["product_key"] == "biz"
            assert imported_data["definition_key"] == template_key

            started = await client.post(
                _INTERNAL_INSTANCES,
                json={
                    "definition_key": template_key,
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_ok,
                    "initiator_id": "1001",
                    "initiator_name": "通用产品发起",
                },
                headers={"Idempotency-Key": self.slug("idem_start_ok")},
            )
            self.assert_no_error(started)
            started_data: Any = started.json()["data"]
            assert started_data["status"] == "running"
            assert started_data["business_type"] == _BUSINESS_TYPE
            assert started_data["business_id"] == doc_ok
            instance_id = int(started_data["id"])

            task_item = await self._pending_task(doc_ok)
            assert int(task_item["instance"]["id"]) == instance_id
            approved = await self.http.post(
                f"{_API}/tasks/{task_item['id']}/approve",
                json={"action": "approve", "comment": "同意通过"},
                headers={"Idempotency-Key": self.slug("idem_approve_ok")},
            )
            self.assert_no_error(approved)
            assert approved.json()["data"]["status"] == "finished"

            events = await self._wf_events(instance_id)
            assert [str(row.event_type) for row in events] == [
                "wf.instance.started",
                "wf.task.created",
                "wf.task.completed",
                "wf.instance.finished",
            ]
            for row in events:
                self._assert_event_contract(row)
            finished_payload: Any = dict(events[-1].payload)
            assert finished_payload["result"] == "finished"
            assert finished_payload["business_type"] == _BUSINESS_TYPE
            assert finished_payload["business_id"] == doc_ok
            assert finished_payload["definition_key"] == template_key

            # 重复投递模拟：同事件标识再次投递不重复更新业务单据状态
            deliveries: ConcurrentStableList[SysOutbox] = ConcurrentStableList(events)
            deliveries.add(events[-1])
            doc_state, applied, consumed = self._consume_idempotently(deliveries)
            assert len(consumed) == 4
            assert applied == 1
            assert doc_state.get("status") == "finished"

            queried = await client.get(
                _INTERNAL_INSTANCES,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_ok},
            )
            self.assert_no_error(queried)
            result: Any = queried.json()["data"]
            assert result["total"] == 1
            final_item: Any = result["list"][0]
            assert int(final_item["id"]) == instance_id
            assert final_item["status"] == "finished"
            assert final_item["ended_at"] is not None
            assert final_item["definition_key"] == template_key
            assert final_item["business_type"] == _BUSINESS_TYPE and final_item["business_id"] == doc_ok

            rejected_start = await client.post(
                _INTERNAL_INSTANCES,
                json={
                    "definition_key": template_key,
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_reject,
                    "initiator_id": "1001",
                },
                headers={"Idempotency-Key": self.slug("idem_start_rej")},
            )
            self.assert_no_error(rejected_start)
            rejected_instance = int(rejected_start.json()["data"]["id"])

            rejected_task = await self._pending_task(doc_reject)
            rejected = await self.http.post(
                f"{_API}/tasks/{rejected_task['id']}/approve",
                json={"action": "reject", "comment": "驳回终止", "reject_mode": "terminate"},
                headers={"Idempotency-Key": self.slug("idem_approve_rej")},
            )
            self.assert_no_error(rejected)
            assert rejected.json()["data"]["status"] == "rejected"

            rejected_events = await self._wf_events(rejected_instance)
            assert [str(row.event_type) for row in rejected_events] == [
                "wf.instance.started",
                "wf.task.created",
                "wf.task.completed",
                "wf.instance.rejected",
            ]
            for row in rejected_events:
                self._assert_event_contract(row)
            rejected_payload: Any = dict(rejected_events[-1].payload)
            assert rejected_payload["business_type"] == _BUSINESS_TYPE
            assert rejected_payload["business_id"] == doc_reject
            assert rejected_payload["action"] == "reject"
            assert rejected_payload["node_id"] == "only"
            assert rejected_payload["comment"] == "驳回终止"

            rejected_deliveries: ConcurrentStableList[SysOutbox] = ConcurrentStableList(rejected_events)
            rejected_deliveries.add(rejected_events[-1])
            rej_state, rej_applied, rej_consumed = self._consume_idempotently(rejected_deliveries)
            assert len(rej_consumed) == 4
            assert rej_applied == 1
            assert rej_state.get("status") == "rejected"

            queried_reject = await client.get(
                _INTERNAL_INSTANCES,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_reject},
            )
            self.assert_no_error(queried_reject)
            reject_result: Any = queried_reject.json()["data"]
            assert reject_result["total"] == 1
            reject_item: Any = reject_result["list"][0]
            assert int(reject_item["id"]) == rejected_instance
            assert reject_item["status"] == "rejected"
            assert reject_item["ended_at"] is not None
