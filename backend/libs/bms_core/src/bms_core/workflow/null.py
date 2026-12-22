"""workflow 能力域缺省实现（Null Object）：占位返回、无副作用（02-3 自 bms_core.workflow.base.py 迁入）。"""

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.workflow.base import (
    NULL_INSTANCE_ID,
    BaseWorkflowEngine,
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
    WorkflowEventTriggerResultValue,
)

__all__ = [
    "NullWorkflowEngine",
]


class NullWorkflowEngine(BaseWorkflowEngine, BaseNullObject):
    """占位工作流引擎：部署空操作、启动 / 完成任务固定返回占位实例（不连引擎）。"""

    async def deploy(self, definition: ProcessDefinition) -> None:
        """空操作（占位不部署）。

        Args:
            definition: 流程定义（占位忽略）。
        """

    async def start(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
        idempotency_key: str | None = None,
        initiator_id: int | None = None,
        initiator_name: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            definition_key: 流程标识（占位回显）。
            business_type: 业务类型（占位回显）。
            business_id: 业务单据 id（占位回显）。
            variables: 启动流程变量（占位忽略）。
            idempotency_key: 启动幂等键（占位忽略）。
            initiator_id: 发起人用户标识（占位忽略）。
            initiator_name: 发起人展示名（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="running"`）。
        """
        del variables, idempotency_key, initiator_id, initiator_name
        return ProcessInstance(
            process_id=NULL_INSTANCE_ID,
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node="start",
            status="running",
        )

    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            task_id: 任务 id（占位忽略）。
            action: 审批动作（占位忽略）。
            variables: 推进变量（占位忽略）。
            comment: 审批意见 / 评论（占位忽略）。
            attachments: 附件列表（占位忽略）。
            reject_mode: 驳回去向（占位忽略）。
            target_node_id: 驳回目标节点（占位忽略）。
            operator_id: 操作人用户标识（占位忽略）。
            idempotency_key: 写接口幂等键（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="finished"`）。
        """
        del task_id, action, variables, comment, attachments, reject_mode, target_node_id, operator_id, idempotency_key
        return ProcessInstance(process_id=NULL_INSTANCE_ID, status="finished")

    async def withdraw_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            instance_id: 实例 id（占位忽略）。
            operator_id: 操作人用户标识（占位忽略）。
            comment: 撤回意见（占位忽略）。
            attachments: 附件列表（占位忽略）。
            idempotency_key: 写接口幂等键（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="rejected"`）。
        """
        del instance_id, operator_id, comment, attachments, idempotency_key
        return ProcessInstance(process_id=NULL_INSTANCE_ID, status="rejected")

    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            task_id: 任务 id（占位忽略）。
            target_user_id: 目标审批人用户标识（占位忽略）。
            comment: 转办意见（占位忽略）。
            operator_id: 操作人用户标识（占位忽略）。
            idempotency_key: 写接口幂等键（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="running"`）。
        """
        del task_id, target_user_id, comment, operator_id, idempotency_key
        return ProcessInstance(process_id=NULL_INSTANCE_ID, status="running")

    async def abort_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            instance_id: 实例 id（占位忽略）。
            operator_id: 操作人用户标识（占位忽略）。
            comment: 管理操作意见（占位忽略）。
            idempotency_key: 写接口幂等键（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="rejected"`）。
        """
        del instance_id, operator_id, comment, idempotency_key
        return ProcessInstance(process_id=NULL_INSTANCE_ID, status="rejected")

    async def resume_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """固定返回占位实例（不连引擎）。

        Args:
            instance_id: 实例 id（占位忽略）。
            operator_id: 操作人用户标识（占位忽略）。
            comment: 管理操作意见（占位忽略）。
            idempotency_key: 写接口幂等键（占位忽略）。

        Returns:
            ProcessInstance: 占位实例（`process_id` 为 `NULL_INSTANCE_ID`、`status="running"`）。
        """
        del instance_id, operator_id, comment, idempotency_key
        return ProcessInstance(process_id=NULL_INSTANCE_ID, status="running")

    async def trigger_event(
        self,
        event_type: str,
        event_name: str,
        *,
        correlation_key: str | None = None,
        business_type: str | None = None,
        business_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
        trigger_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkflowEventTriggerResultValue:
        """固定返回未匹配占位结果（不连引擎、无副作用）。

        Args:
            event_type: 事件类型（占位回显）。
            event_name: 事件名（占位回显）。
            correlation_key: 关联键（占位忽略）。
            business_type: 业务类型（占位忽略）。
            business_id: 业务单据标识（占位忽略）。
            payload: 事件负载（占位忽略）。
            trigger_ref: 外部触发引用（占位忽略）。
            idempotency_key: 幂等键（占位忽略）。

        Returns:
            WorkflowEventTriggerResultValue: `status="unmatched"`、各项计数 0 的占位结果。
        """
        del correlation_key, business_type, business_id, payload, trigger_ref, idempotency_key
        return WorkflowEventTriggerResultValue(event_type=event_type, event_name=event_name, status="unmatched")
