"""审批记录仓储（`wf_record`）：五类动作记录写入、按实例分页查询与幂等键查询。"""

from __future__ import annotations

from sqlalchemy import func, select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_workflow.domains.workflow.models.record import WfRecord

__all__ = ["WfRecordRepository"]


class WfRecordRepository(BaseDbRepository[WfRecord]):
    """审批记录仓储（全链路动作记录写入与实例时间线分页查询）。"""

    model = WfRecord
    sortable_fields = ConcurrentStableSet({"id", "created_at", "action"})

    async def get_by_idempotency_key(self, idempotency_key: str) -> WfRecord | None:
        """按写接口幂等键取未删记录（重复提交拦截用）。

        Args:
            idempotency_key: 幂等键原文。

        Returns:
            WfRecord | None: 既有记录行；不存在返回 None。
        """
        statement = (
            self._select().where(WfRecord.idempotency_key == idempotency_key).order_by(WfRecord.id.desc()).limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def page_for_instance(
        self,
        query: BasePageQuery,
        instance_id: int,
    ) -> tuple[ConcurrentStableList[WfRecord], int]:
        """实例审批记录分页查询（排序白名单 `created_at` / `id` / `action`，缺省正序）。

        Args:
            query: 页码分页与排序请求。
            instance_id: 流程实例主键。

        Returns:
            tuple[ConcurrentStableList[WfRecord], int]: （当页记录, 总数）。
        """
        statement = self._select().where(WfRecord.instance_id == instance_id)
        total = int((await self._session.execute(select(func.count()).select_from(statement.subquery()))).scalar_one())
        sort = self._resolve_sort(query)
        ordered = (
            self._apply_sort(statement, sort)
            if sort
            else statement.order_by(WfRecord.created_at.asc(), WfRecord.id.asc())
        )
        rows = (
            (await self._session.execute(ordered.limit(query.size).offset((query.page - 1) * query.size)))
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows), total

    async def record_action(
        self,
        *,
        instance_id: int,
        task_id: int | None,
        node_instance_id: int | None,
        node_id: str | None,
        node_name: str | None,
        assignee_id: int,
        assignee_name: str,
        action: str,
        comment: str | None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        target_node_id: str | None,
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str,
    ) -> WfRecord:
        """写入一条审批动作记录（同意 / 驳回 / 撤回 / 评论；转办走 `record_transfer`）。

        Args:
            instance_id: 所属流程实例主键。
            task_id: 关联任务主键（实例级动作为空）。
            node_instance_id: 节点实例主键（实例级动作为空）。
            node_id: BPMN 节点标识。
            node_name: 节点名称快照。
            assignee_id: 动作执行人用户标识。
            assignee_name: 动作执行人展示名快照。
            action: 动作（`approve` / `reject` / `withdraw` / `comment`）。
            comment: 审批意见 / 评论原文。
            attachments: 归一后的附件对象数组。
            target_node_id: 驳回退回目标节点 ID（终止为空）。
            variables: 动作携带变量。
            idempotency_key: 写接口幂等键。

        Returns:
            WfRecord: 新建记录行。
        """
        return await self.create(
            instance_id=instance_id,
            task_id=task_id,
            node_instance_id=node_instance_id,
            node_id=node_id,
            node_name=node_name[:128] if node_name is not None else None,
            assignee_id=assignee_id,
            assignee_name=assignee_name[:128],
            action=action,
            comment=comment,
            attachments=attachments,
            target_node_id=target_node_id,
            variables=variables,
            idempotency_key=idempotency_key,
        )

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
            idempotency_key: 写接口幂等键（可选头或内部唯一键）。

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
            attachments=ConcurrentStableList[ConcurrentStableDict[str, object]](),
            target_node_id=None,
            transfer_to_id=transfer_to_id,
            transfer_to_name=transfer_to_name[:128],
            target_task_id=target_task_id,
            variables=ConcurrentStableDict[str, object](),
            idempotency_key=idempotency_key,
        )
