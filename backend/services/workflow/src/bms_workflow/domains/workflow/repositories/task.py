"""审批待办仓储（`wf_task`）：实例待办清单读取与状态更新。"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.task import WfTask

__all__ = ["WfTaskRepository"]


class WfTaskRepository(BaseDbRepository[WfTask]):
    """审批任务仓储（待办 / 已办 / 取消）。"""

    model = WfTask

    async def list_pending_for_node(self, node_instance_id: int) -> ConcurrentStableList[WfTask]:
        """取节点实例全部待处理任务（按主键升序）。

        Args:
            node_instance_id: 节点实例主键。

        Returns:
            ConcurrentStableList[WfTask]: 待处理任务清单。
        """
        statement = (
            self._select()
            .where(WfTask.node_instance_id == node_instance_id, WfTask.status == "pending")
            .order_by(WfTask.id.asc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def list_pending_for_instance(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        """取实例全部待处理任务（按主键升序）。

        Args:
            instance_id: 实例主键。

        Returns:
            ConcurrentStableList[WfTask]: 待处理任务清单。
        """
        statement = (
            self._select()
            .where(WfTask.instance_id == instance_id, WfTask.status == "pending")
            .order_by(WfTask.id.asc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def exists_pending_for_assignee(self, instance_id: int, assignee_id: int) -> bool:
        """指定审批人在实例下是否存在待处理任务（详情 `approvable` 判定）。

        Args:
            instance_id: 实例主键。
            assignee_id: 审批人用户标识。

        Returns:
            bool: 存在 pending 任务返回 True。
        """
        statement = (
            self._select()
            .where(
                WfTask.instance_id == instance_id,
                WfTask.assignee_id == assignee_id,
                WfTask.status == "pending",
            )
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first() is not None
