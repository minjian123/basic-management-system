"""审批记录仓储（`wf_record`）：转办记录写入（其余动作记录归 03_03）。"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.record import WfRecord

__all__ = ["WfRecordRepository"]


class WfRecordRepository(BaseDbRepository[WfRecord]):
    """审批记录仓储（转办记录创建；五类动作记录由 03_03 增量扩展）。"""

    model = WfRecord

    async def record_transfer(
        self,
        *,
        instance_id: int,
        task_id: int,
        node_instance_id: int,
        node_id: str,
        node_name: str,
        assignee_id: int,
        assignee_name: str,
        comment: str | None,
        transfer_to_id: int,
        transfer_to_name: str,
        target_task_id: int,
        idempotency_key: str,
    ) -> WfRecord:
        """写入一条转办记录（`action=transfer`）。

        Args:
            instance_id: 所属流程实例主键。
            task_id: 原任务主键（转办对象）。
            node_instance_id: 节点实例主键。
            node_id: BPMN 节点标识。
            node_name: 节点名称快照。
            assignee_id: 操作人（原审批人）用户标识。
            assignee_name: 操作人展示名快照。
            comment: 转办意见（可空）。
            transfer_to_id: 目标审批人用户标识。
            transfer_to_name: 目标审批人展示名快照。
            target_task_id: 新建目标任务主键。
            idempotency_key: 内部唯一幂等键（03_04 统一接入请求幂等头后绑定）。

        Returns:
            WfRecord: 新建记录行。
        """
        return await self.create(
            instance_id=instance_id,
            task_id=task_id,
            node_instance_id=node_instance_id,
            node_id=node_id,
            node_name=node_name[:128],
            assignee_id=assignee_id,
            assignee_name=assignee_name[:128],
            action="transfer",
            comment=comment,
            attachments=ConcurrentStableList[object](),
            target_node_id=None,
            transfer_to_id=transfer_to_id,
            transfer_to_name=transfer_to_name[:128],
            target_task_id=target_task_id,
            variables=ConcurrentStableDict[str, object](),
            idempotency_key=idempotency_key,
        )
