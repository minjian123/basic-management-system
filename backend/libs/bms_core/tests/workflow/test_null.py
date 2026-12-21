"""工作流占位引擎（Kiwi 2877）。

为什么钉住：占位引擎让未接真实工作流阶段的服务仍能启动并跑通审批骨架。它的语义必须是
「不连引擎、固定返回占位实例、不产生副作用」——占位期若偷偷推进真实流程或写库，
业务侧会拿到看似成功却无实例的审批结果；回显字段（流程标识 / 业务位 / 当前节点）也必须保留，
否则前端拿到占位实例后无法定位是哪张单据。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.workflow.base import NULL_INSTANCE_ID, ProcessDefinition, WorkflowAction
from bms_core.workflow.null import NullWorkflowEngine

pytestmark = pytest.mark.kiwi_id(2877)


class TestDeploy(UnitCase):
    """部署：占位空操作（不落库、不抛错）。"""

    async def test_deploy_is_noop(self) -> None:
        """部署定义直接返回 None（占位期不校验 BPMN 内容）。"""
        engine = NullWorkflowEngine()

        assert await engine.deploy(ProcessDefinition(definition_key="leave", bpmn_xml="<xml/>")) is None


class TestStart(UnitCase):
    """启动：固定占位实例 + 回显入参。"""

    async def test_start_returns_placeholder_instance(self) -> None:
        """占位实例 id 固定、状态运行中、当前节点为起点。"""
        engine = NullWorkflowEngine()

        instance = await engine.start("leave", business_type="hr_leave", business_id="42")

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.definition_key == "leave"
        assert instance.business_type == "hr_leave"
        assert instance.business_id == "42"
        assert instance.current_node == "start"
        assert instance.status == "running"

    async def test_start_accepts_new_optional_arguments(self) -> None:
        """启动契约新增可选参数（变量 / 幂等键 / 发起人）被占位实现接受并忽略。"""
        engine = NullWorkflowEngine()

        instance = await engine.start(
            "leave",
            business_type="hr_leave",
            business_id="42",
            variables=ConcurrentStableDict({"days": 3}),
            idempotency_key="idem-1",
            initiator_id=1001,
            initiator_name="张三",
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "running"


class TestCompleteTask(UnitCase):
    """完成任务：固定返回完成态占位实例。"""

    async def test_complete_task_returns_finished_instance(self) -> None:
        """完成任务返回完成态占位实例（忽略任务 id / 动作 / 变量）。"""
        engine = NullWorkflowEngine()

        instance = await engine.complete_task(
            "task-1",
            action=WorkflowAction.APPROVE,
            variables=ConcurrentStableDict({"approved": True}),
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "finished"

    async def test_complete_task_accepts_missing_variables(self) -> None:
        """变量可省略（占位不读变量）。"""
        engine = NullWorkflowEngine()

        instance = await engine.complete_task("task-1", action=WorkflowAction.REJECT)

        assert instance.status == "finished"

    async def test_complete_task_accepts_action_optional_arguments(self) -> None:
        """03_03 扩展的审批动作可选参数被占位实现接受并忽略。"""
        engine = NullWorkflowEngine()
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict[str, object]({"file_id": "f1", "name": "附件"}),)
        )

        instance = await engine.complete_task(
            "task-1",
            action=WorkflowAction.REJECT,
            comment="退回补充",
            attachments=attachments,
            reject_mode="terminate",
            target_node_id="n1",
            operator_id=1001,
            idempotency_key="idem-1",
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "finished"


class TestWithdrawInstance(UnitCase):
    """撤回实例：固定返回已驳回占位实例（不连引擎）。"""

    async def test_withdraw_instance_returns_rejected_placeholder(self) -> None:
        """撤回占位返回已驳回态占位实例（忽略入参）。"""
        engine = NullWorkflowEngine()
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict[str, object]({"file_id": "f1", "name": "附件"}),)
        )

        instance = await engine.withdraw_instance(
            "instance-1",
            operator_id=1001,
            comment="撤回",
            attachments=attachments,
            idempotency_key="idem-2",
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "rejected"


class TestTransferTask(UnitCase):
    """转办：固定返回运行中占位实例（不连引擎）。"""

    async def test_transfer_task_returns_running_placeholder(self) -> None:
        """转办返回占位实例（忽略任务 id / 目标 / 意见）。"""
        engine = NullWorkflowEngine()

        instance = await engine.transfer_task("task-1", target_user_id=1002, comment="请代办")

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "running"


class TestAbnormalManagement(UnitCase):
    """异常实例管理：中止 / 恢复固定返回占位实例（不连引擎）。"""

    async def test_abort_instance_returns_rejected_placeholder(self) -> None:
        """中止占位返回已驳回态占位实例，接受并忽略新参数。"""
        engine = NullWorkflowEngine()

        instance = await engine.abort_instance(
            "instance-1", operator_id=1001, comment="人工中止", idempotency_key="idem-3"
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "rejected"

    async def test_trigger_event_returns_unmatched_placeholder(self) -> None:
        """事件触发占位返回 unmatched 结果，接受并忽略新参数。"""
        engine = NullWorkflowEngine()

        result = await engine.trigger_event(
            "message",
            "approve_msg",
            correlation_key="biz-1",
            business_type="test_bill",
            business_id="biz-1",
            payload=ConcurrentStableDict({"approved": True}),
            trigger_ref="ref-1",
            idempotency_key="idem-5",
        )

        assert (result.event_type, result.event_name, result.status) == ("message", "approve_msg", "unmatched")
        assert (result.matched, result.triggered, result.skipped, result.expired, result.canceled, result.failed) == (
            0,
            0,
            0,
            0,
            0,
            0,
        )
        assert result.truncated is False
        assert list(result.instances) == []

    async def test_resume_instance_returns_running_placeholder(self) -> None:
        """恢复占位返回运行中态占位实例，接受并忽略新参数。"""
        engine = NullWorkflowEngine()

        instance = await engine.resume_instance(
            "instance-1", operator_id=1001, comment="人工恢复", idempotency_key="idem-4"
        )

        assert instance.process_id == NULL_INSTANCE_ID
        assert instance.status == "running"


class TestPlaceholderShape(UnitCase):
    """占位实现形状：登记为 null 能力且可被装配识别。"""

    def test_is_null_object(self) -> None:
        """标记为占位实现（启动校验与清单可见）。"""
        assert isinstance(NullWorkflowEngine(), BaseNullObject)

    def test_keeps_contract_keys(self) -> None:
        """保留能力域键与实现名（不得另起插件键绕开装配）。"""
        engine = NullWorkflowEngine()

        assert (engine.key, engine.plugin_key, engine.plugin_name) == ("workflow_engine", "workflow_engine", "null")
