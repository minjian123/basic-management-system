"""事件等待仓储（`wf_event_wait`）：等待查询、到期扫描、条件状态迁移与保留期清理。"""

from __future__ import annotations

from datetime import datetime

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstance

__all__ = ["WfEventWaitRepository"]


class WfEventWaitRepository(BaseDbRepository[WfEventWait]):
    """定时 / 消息 / 信号事件等待记录仓储。"""

    model = WfEventWait

    async def list_waiting_for_instance(self, instance_id: int) -> ConcurrentStableList[WfEventWait]:
        """取实例全部等待中记录（按主键升序）。

        Args:
            instance_id: 流程实例主键。

        Returns:
            ConcurrentStableList[WfEventWait]: `status=waiting` 的等待行清单。
        """
        statement = (
            self._select()
            .where(WfEventWait.instance_id == instance_id, WfEventWait.status == "waiting")
            .order_by(WfEventWait.id.asc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def list_waiting_messages(
        self,
        event_name: str,
        *,
        correlation_key: str | None = None,
        business_type: str | None = None,
        business_id: str | None = None,
        limit: int | None = None,
    ) -> ConcurrentStableList[WfEventWait]:
        """查询等待中的定向消息捕获（按事件名 + 关联键或实例业务绑定过滤）。

        Args:
            event_name: 消息名（BPMN 顶层 `message/@name`）。
            correlation_key: 自定义 / 业务关联键（精确匹配等待行 `correlation_key`）。
            business_type: 业务类型（与 `business_id` 成对时按实例业务绑定过滤）。
            business_id: 业务单据标识（与 `business_type` 成对时按实例业务绑定过滤）。
            limit: 返回条数上限（None 不限）。

        Returns:
            ConcurrentStableList[WfEventWait]: 候选等待行（按主键升序）。
        """
        statement = self._select().where(
            WfEventWait.status == "waiting",
            WfEventWait.event_type == "message",
            WfEventWait.event_name == event_name,
        )
        if correlation_key is not None:
            statement = statement.where(WfEventWait.correlation_key == correlation_key)
        if business_type is not None and business_id is not None:
            statement = statement.join(WfInstance, WfEventWait.instance_id == WfInstance.id).where(
                WfInstance.business_type == business_type,
                WfInstance.business_id == business_id,
            )
        statement = statement.order_by(WfEventWait.id.asc())
        if limit is not None:
            statement = statement.limit(limit)
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def list_waiting_signals(
        self,
        event_name: str,
        *,
        limit: int | None = None,
    ) -> ConcurrentStableList[WfEventWait]:
        """查询等待中的广播信号捕获（按事件名匹配租户内全部等待信号）。

        Args:
            event_name: 信号名（BPMN 顶层 `signal/@name`）。
            limit: 返回条数上限（None 不限）。

        Returns:
            ConcurrentStableList[WfEventWait]: 候选等待行（按主键升序）。
        """
        statement = (
            self._select()
            .where(
                WfEventWait.status == "waiting",
                WfEventWait.event_type == "signal",
                WfEventWait.event_name == event_name,
            )
            .order_by(WfEventWait.id.asc())
        )
        if limit is not None:
            statement = statement.limit(limit)
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def list_due_timers(self, now: datetime, *, limit: int) -> ConcurrentStableList[WfEventWait]:
        """查询到期未触发的定时等待行（按到期时刻、主键升序）。

        Args:
            now: 当前 UTC naive 时刻。
            limit: 单轮最多返回条数。

        Returns:
            ConcurrentStableList[WfEventWait]: 到期等待行。
        """
        statement = (
            self._select()
            .where(
                WfEventWait.status == "waiting",
                WfEventWait.event_type == "timer",
                WfEventWait.due_at.is_not(None),
                WfEventWait.due_at <= now,
            )
            .order_by(WfEventWait.due_at.asc(), WfEventWait.id.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def transition_if_waiting(
        self,
        wait_id: int,
        *,
        values: ConcurrentStableDict[str, object],
    ) -> bool:
        """仅当等待行仍为 `waiting` 时条件更新（防重复触发 / 并发取消覆盖）。

        Args:
            wait_id: 等待行主键。
            values: 待更新业务字段。

        Returns:
            bool: 命中并更新一行返回 True；已非等待 / 不存在返回 False。
        """
        match = ConcurrentStableList((WfEventWait.id == wait_id, WfEventWait.status == "waiting"))
        return await self.update_where(match, values=values) == 1

    async def list_terminal_before(self, cutoff: datetime, *, limit: int) -> ConcurrentStableList[WfEventWait]:
        """查询保留期到期的终态等待行（供软删除清理）。

        Args:
            cutoff: 保留期截止时刻（UTC naive，`updated_at < cutoff`）。
            limit: 单轮最多返回条数。

        Returns:
            ConcurrentStableList[WfEventWait]: 终态等待行（按主键升序）。
        """
        statement = (
            self._select()
            .where(
                WfEventWait.status.in_(("triggered", "expired", "canceled")),
                WfEventWait.updated_at < cutoff,
            )
            .order_by(WfEventWait.id.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)
