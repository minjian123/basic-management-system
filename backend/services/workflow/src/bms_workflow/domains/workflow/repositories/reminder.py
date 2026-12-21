"""待办超时提醒记录仓储（`wf_task_reminder`）：查重、原子插入、状态推进与清理候选。

表结构以数据表文件 `wf_task_reminder.md` 为唯一事实源；唯一约束含可空 `deleted_at`
（未删除行不防重），去重由应用层查重 + 任务行锁 + `insert_if_absent` 原子插入保证。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, or_, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.models.task import WfTask, WfTaskReminder

__all__ = ["WfTaskReminderRepository"]


class WfTaskReminderRepository(BaseDbRepository[WfTaskReminder]):
    """待办超时提醒记录仓储（`wf_task_reminder`）。"""

    model = WfTaskReminder

    def task_key_where(self, task_id: int, reminder_key: str) -> ConcurrentStableList[ColumnElement[bool]]:
        """同待办同提醒键定位条件（未软删过滤由基座方法追加）。

        Args:
            task_id: 审批任务主键。
            reminder_key: 提醒键（同一待办同一阈值只提醒一次）。

        Returns:
            ConcurrentStableList[ColumnElement[bool]]: 定位条件列表。
        """
        conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
        conditions.add(WfTaskReminder.task_id == task_id)
        conditions.add(WfTaskReminder.reminder_key == reminder_key)
        return conditions

    async def get_by_task_key(self, task_id: int, reminder_key: str) -> WfTaskReminder | None:
        """按待办 + 提醒键取未软删提醒记录（多条历史兜底取首条）。

        Args:
            task_id: 审批任务主键。
            reminder_key: 提醒键。

        Returns:
            WfTaskReminder | None: 命中记录；不存在返回 None。
        """
        statement = (
            self._select()
            .where(WfTaskReminder.task_id == task_id, WfTaskReminder.reminder_key == reminder_key)
            .order_by(WfTaskReminder.id.asc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def mark_sent(self, reminder_id: int, *, threshold_days: int, reminded_at: datetime) -> bool:
        """把提醒记录推进为 `sent`（仅对非 `sent` 行生效）。

        Args:
            reminder_id: 提醒记录主键。
            threshold_days: 阈值换算天数。
            reminded_at: 提醒成功时间（UTC naive）。

        Returns:
            bool: 命中并更新一行返回 True；已 `sent` / 不存在返回 False。
        """
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        values.set("status", "sent")
        values.set("threshold_days", threshold_days)
        values.set("reminded_at", reminded_at)
        values.set("error_message", None)
        match = ConcurrentStableList((WfTaskReminder.id == reminder_id, WfTaskReminder.status != "sent"))
        return await self.update_where(match, values=values) == 1

    async def mark_failed(self, reminder_id: int, *, threshold_days: int, error_message: str) -> bool:
        """把提醒记录标记为 `failed`（仅对非 `sent` 行生效，保留诊断）。

        Args:
            reminder_id: 提醒记录主键。
            threshold_days: 阈值换算天数。
            error_message: 失败原因（调用方已截断 ≤512）。

        Returns:
            bool: 命中并更新一行返回 True；已 `sent` / 不存在返回 False。
        """
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        values.set("status", "failed")
        values.set("threshold_days", threshold_days)
        values.set("reminded_at", None)
        values.set("error_message", error_message)
        match = ConcurrentStableList((WfTaskReminder.id == reminder_id, WfTaskReminder.status != "sent"))
        return await self.update_where(match, values=values) == 1

    async def list_cleanup_candidates(
        self,
        cutoff: datetime,
        *,
        limit: int,
    ) -> ConcurrentStableList[WfTaskReminder]:
        """查询保留期到期的终态提醒记录（供软删除清理）。

        条件：未软删、`status=sent`、`reminded_at <= cutoff`，且关联任务不存在 / 已软删 /
        状态非 `pending`，或关联实例不存在 / 已软删 / 状态非 `running`；活跃待办提醒记录永不选中。

        Args:
            cutoff: 保留期截止时刻（UTC naive）。
            limit: 单轮最多返回条数。

        Returns:
            ConcurrentStableList[WfTaskReminder]: 清理候选（按提醒时间、主键升序）。
        """
        statement = (
            select(WfTaskReminder)
            .outerjoin(WfTask, WfTask.id == WfTaskReminder.task_id)
            .outerjoin(WfInstance, WfInstance.id == WfTaskReminder.instance_id)
            .where(
                *self._scope_where(),
                WfTaskReminder.status == "sent",
                WfTaskReminder.reminded_at.is_not(None),
                WfTaskReminder.reminded_at <= cutoff,
                or_(
                    WfTask.id.is_(None),
                    WfTask.deleted_at.is_not(None),
                    WfTask.status != "pending",
                    WfInstance.id.is_(None),
                    WfInstance.deleted_at.is_not(None),
                    WfInstance.status != "running",
                ),
            )
            .order_by(WfTaskReminder.reminded_at.asc(), WfTaskReminder.id.asc())
            .limit(max(1, int(limit)))
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)
