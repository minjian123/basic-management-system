"""审批待办仓储（`wf_task`）：实例待办清单读取、状态更新与个人任务中心分页 / 计数。"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from sqlalchemy import Select, and_, func, or_, select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_core.schemas.sorting import SortDirection, SortSpec
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.models.task import WfTask, WfTaskReminder

__all__ = ["WfTaskRepository"]

_TODO_SORTABLE: ConcurrentStableSet[str] = ConcurrentStableSet({"created_at", "deadline", "id"})
_DONE_SORTABLE: ConcurrentStableSet[str] = ConcurrentStableSet({"completed_at", "created_at", "id"})
_DEFAULT_TODO_SORT: ConcurrentStableList[SortSpec] = ConcurrentStableList(
    (
        SortSpec(field="deadline", direction=SortDirection.ASC),
        SortSpec(field="created_at", direction=SortDirection.DESC),
        SortSpec(field="id", direction=SortDirection.DESC),
    )
)
_DEFAULT_DONE_SORT: ConcurrentStableList[SortSpec] = ConcurrentStableList(
    (
        SortSpec(field="completed_at", direction=SortDirection.DESC),
        SortSpec(field="id", direction=SortDirection.DESC),
    )
)
_TASK_INSTANCE_ROW = tuple[WfTask, WfInstance]


class WfTaskRepository(BaseDbRepository[WfTask]):
    """审批任务仓储（待办 / 已办 / 取消 / 个人任务中心查询）。"""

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

    async def update_if_pending(self, task_id: int, *, values: ConcurrentStableDict[str, object]) -> bool:
        """仅当任务仍为待办时原子更新（写事务内并发条件更新兜底）。

        Args:
            task_id: 任务主键。
            values: 待更新业务字段（不含系统保留列）。

        Returns:
            bool: 命中并更新一行返回 True；任务已非待办 / 不存在返回 False。
        """
        match = ConcurrentStableList((WfTask.id == task_id, WfTask.status == "pending"))
        return await self.update_where(match, values=values) == 1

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

    async def page_todo_for_assignee(
        self,
        query: BasePageQuery,
        *,
        assignee_id: int,
        business_type: str | None = None,
        business_id: str | None = None,
        definition_key: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]:
        """我的待办分页查询（任务 pending 且实例 running，按截止时间优先）。

        Args:
            query: 页码分页与排序请求。
            assignee_id: 当前审批人用户标识（固有过滤）。
            business_type: 业务类型精确筛选。
            business_id: 业务单据标识精确筛选。
            definition_key: 流程标识精确筛选。
            start_at: 任务创建时间下限（UTC）。
            end_at: 任务创建时间上限（UTC）。

        Returns:
            tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]: （任务 + 实例行对清单, 总数）。
        """
        return await self._page_for_assignee(
            query,
            assignee_id=assignee_id,
            task_status="pending",
            instance_status="running",
            business_type=business_type,
            business_id=business_id,
            definition_key=definition_key,
            start_at=start_at,
            end_at=end_at,
            sortable=_TODO_SORTABLE,
            default_sort=_DEFAULT_TODO_SORT,
        )

    async def page_done_for_assignee(
        self,
        query: BasePageQuery,
        *,
        assignee_id: int,
        business_type: str | None = None,
        business_id: str | None = None,
        definition_key: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]:
        """我的已办分页查询（任务 done，不限实例状态，按完成时间倒序）。

        Args:
            query: 页码分页与排序请求。
            assignee_id: 当前审批人用户标识（固有过滤）。
            business_type: 业务类型精确筛选。
            business_id: 业务单据标识精确筛选。
            definition_key: 流程标识精确筛选。
            start_at: 任务完成时间下限（UTC）。
            end_at: 任务完成时间上限（UTC）。

        Returns:
            tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]: （任务 + 实例行对清单, 总数）。
        """
        return await self._page_for_assignee(
            query,
            assignee_id=assignee_id,
            task_status="done",
            instance_status=None,
            business_type=business_type,
            business_id=business_id,
            definition_key=definition_key,
            start_at=start_at,
            end_at=end_at,
            sortable=_DONE_SORTABLE,
            default_sort=_DEFAULT_DONE_SORT,
        )

    async def count_pending_for_assignee(self, assignee_id: int, *, instance_status: str = "running") -> int:
        """统计审批人可见待办数（待办列表同口径，按任务条数）。

        Args:
            assignee_id: 审批人用户标识。
            instance_status: 所属实例状态（缺省 running，与待办可见集合一致）。

        Returns:
            int: 待办任务条数。
        """
        statement = (
            select(func.count(WfTask.id)).select_from(WfTask).join(WfInstance, WfTask.instance_id == WfInstance.id)
        )
        statement = statement.where(
            *self._scope_where(),
            WfInstance.deleted_at.is_(None),
            WfTask.assignee_id == assignee_id,
            WfTask.status == "pending",
            WfInstance.status == instance_status,
        )
        return int((await self._session.execute(statement)).scalar_one())

    async def _page_for_assignee(
        self,
        query: BasePageQuery,
        *,
        assignee_id: int,
        task_status: str,
        instance_status: str | None,
        business_type: str | None,
        business_id: str | None,
        definition_key: str | None,
        start_at: datetime | None,
        end_at: datetime | None,
        sortable: ConcurrentStableSet[str],
        default_sort: ConcurrentStableList[SortSpec],
    ) -> tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]:
        """按审批人分页查询任务与所属实例（待办 / 已办共用实现）。

        Args:
            query: 页码分页与排序请求。
            assignee_id: 审批人用户标识。
            task_status: 任务状态（pending / done）。
            instance_status: 实例状态过滤（None 不限）。
            business_type: 业务类型精确筛选。
            business_id: 业务单据标识精确筛选。
            definition_key: 流程标识精确筛选。
            start_at: 业务时间下限（待办按 created_at，已办按 completed_at）。
            end_at: 业务时间上限。
            sortable: 本端点排序字段白名单。
            default_sort: 无有效排序参数时的默认排序规格。

        Returns:
            tuple[ConcurrentStableList[_TASK_INSTANCE_ROW], int]: （任务 + 实例行对清单, 总数）。
        """
        statement: Select[tuple[WfTask, WfInstance]] = (
            select(WfTask, WfInstance)
            .join(WfInstance, WfTask.instance_id == WfInstance.id)
            .where(*self._scope_where(), WfInstance.deleted_at.is_(None))
        )
        statement = statement.where(WfTask.assignee_id == assignee_id, WfTask.status == task_status)
        if instance_status is not None:
            statement = statement.where(WfInstance.status == instance_status)
        if business_type:
            statement = statement.where(WfInstance.business_type == business_type)
        if business_id:
            statement = statement.where(WfInstance.business_id == business_id)
        if definition_key:
            statement = statement.where(WfInstance.definition_key == definition_key)
        time_column = WfTask.created_at if task_status == "pending" else WfTask.completed_at
        if start_at is not None:
            statement = statement.where(time_column >= start_at)
        if end_at is not None:
            statement = statement.where(time_column <= end_at)
        total = int((await self._session.execute(select(func.count()).select_from(statement.subquery()))).scalar_one())
        sort = query.specs(sortable)
        ordered = self._apply_sort(statement, sort if sort else default_sort)
        rows = (await self._session.execute(ordered.limit(query.size).offset((query.page - 1) * query.size))).all()
        pairs: ConcurrentStableList[_TASK_INSTANCE_ROW] = ConcurrentStableList()
        for task, instance in rows:
            pairs.add((task, instance))
        return pairs, total

    async def get_for_update(self, task_id: int) -> WfTask | None:
        """按主键取任务并加行锁（写事务内复查用；SQLite 忽略锁、PostgreSQL 生效）。

        Args:
            task_id: 任务主键。

        Returns:
            WfTask | None: 未软删任务行；不存在返回 None。
        """
        statement = self._select().where(WfTask.id == task_id).with_for_update()
        return (await self._session.execute(statement)).scalars().first()

    async def list_due_for_reminder(
        self,
        now: datetime,
        *,
        limit: int,
        reminder_key: str,
    ) -> ConcurrentStableList[_TASK_INSTANCE_ROW]:
        """查询到期待提醒的待办与所属实例（按截止时间、主键升序）。

        条件：任务未软删、实例未软删、任务 `pending`、实例 `running`、`deadline <= now`，
        且同待办同提醒键的提醒记录不存在或为 `failed`（已 `sent` 排除）。

        Args:
            now: 当前 UTC naive 时刻。
            limit: 单轮最多返回条数（≥1）。
            reminder_key: 提醒键（同一待办同一阈值只提醒一次）。

        Returns:
            ConcurrentStableList[_TASK_INSTANCE_ROW]: 候选（任务 + 实例行对）。
        """
        statement: Select[tuple[WfTask, WfInstance]] = (
            select(WfTask, WfInstance)
            .join(WfInstance, WfTask.instance_id == WfInstance.id)
            .outerjoin(
                WfTaskReminder,
                and_(
                    WfTaskReminder.task_id == WfTask.id,
                    WfTaskReminder.reminder_key == reminder_key,
                    WfTaskReminder.deleted_at.is_(None),
                ),
            )
            .where(
                *self._scope_where(),
                WfInstance.deleted_at.is_(None),
                WfTask.status == "pending",
                WfInstance.status == "running",
                WfTask.deadline.is_not(None),
                WfTask.deadline <= now,
                or_(WfTaskReminder.id.is_(None), WfTaskReminder.status == "failed"),
            )
            .order_by(WfTask.deadline.asc(), WfTask.id.asc())
            .limit(max(1, int(limit)))
        )
        rows = (await self._session.execute(statement)).all()
        pairs: ConcurrentStableList[_TASK_INSTANCE_ROW] = ConcurrentStableList()
        for task, instance in rows:
            pairs.add((task, instance))
        return pairs

    async def deadlines_by_node_instance(self, instance_id: int) -> ConcurrentStableDict[int, datetime]:
        """聚合实例各节点实例的待办截止时间（非空最小值）。

        Args:
            instance_id: 流程实例主键。

        Returns:
            ConcurrentStableDict[int, datetime]: 节点实例主键 → 最早的非空截止时间。
        """
        statement = (
            select(WfTask.node_instance_id, func.min(WfTask.deadline))
            .where(*self._scope_where(), WfTask.instance_id == instance_id, WfTask.deadline.is_not(None))
            .group_by(WfTask.node_instance_id)
        )
        rows = (await self._session.execute(statement)).all()
        result: ConcurrentStableDict[int, datetime] = ConcurrentStableDict()
        for node_instance_id, deadline in rows:
            result.set(int(node_instance_id), cast("datetime", deadline))
        return result
