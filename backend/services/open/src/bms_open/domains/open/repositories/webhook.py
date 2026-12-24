"""网络回调订阅与推送记录仓储（`sys_webhook` / `sys_webhook_log`）。

- `SysWebhookRepository`：列表（状态 / 事件筛选，事件按带引号事件名 SQL LIKE 精确匹配 + 返回行 JSON
  解析复核）、创建 / 读取 / 更新 / 软删继承基类；`list_enabled` 供订阅匹配器按 `status=enabled`
  索引取启用订阅；
- `SysWebhookLogRepository`：按订阅 + 状态 / 事件筛选分页（默认 `occurred_at DESC, id DESC`）；
- 纯函数 `parse_events` / `event_in_events`：JSON 数组容错解析与事件名精确匹配（列表筛选与匹配器共用）。
"""

from __future__ import annotations

import json
from typing import cast

from sqlalchemy import ColumnElement, func, select

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.serialization import stable_json_dumps
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_core.schemas.sorting import SortDirection, SortSpec
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog

__all__ = [
    "SysWebhookLogRepository",
    "SysWebhookRepository",
    "event_in_events",
    "parse_events",
]


def parse_events(raw: str | None) -> ConcurrentStableList[str]:
    """解析订阅事件集合 JSON 文本（容错：缺失 / 非法 JSON / 非数组返回空列表；仅取字符串元素）。

    Args:
        raw: `sys_webhook.events` 列原文（JSON 数组文本）。

    Returns:
        ConcurrentStableList[str]: 事件名集合（保留原顺序）。
    """
    if not raw:
        return ConcurrentStableList()
    try:
        parsed = json.loads(raw)
    except ValueError, TypeError:
        return ConcurrentStableList()
    if not isinstance(parsed, list):
        return ConcurrentStableList()
    result: ConcurrentStableList[str] = ConcurrentStableList()
    for item in cast("list[object]", parsed):
        if isinstance(item, str):
            result.add(item)
    return result


def event_in_events(raw: str | None, event_type: str) -> bool:
    """判断事件名是否精确在订阅事件集合内（事件名匹配唯一判定）。

    Args:
        raw: `sys_webhook.events` 列原文。
        event_type: 待匹配事件名。

    Returns:
        bool: 命中为 True。
    """
    return event_type in parse_events(raw)


def serialize_events(events: ConcurrentStableList[str]) -> str:
    """序列化事件集合为存储 JSON 数组文本（`ensure_ascii=False`；空集合写 `[]`）。

    Args:
        events: 事件名集合。

    Returns:
        str: JSON 数组文本。
    """
    return stable_json_dumps(events, sort_keys=False)


class SysWebhookRepository(BaseDbRepository[SysWebhook]):
    """网络回调订阅仓储（`sys_webhook`）。"""

    model = SysWebhook
    sortable_fields = ConcurrentStableSet({"id", "name", "status", "fail_count", "created_at", "updated_at"})

    async def list_enabled(self) -> ConcurrentStableList[SysWebhook]:
        """取当前租户库未软删且启用的订阅（按 `status` 索引）。

        Returns:
            ConcurrentStableList[SysWebhook]: 启用订阅清单（插入序）。
        """
        statement = self._select().where(self._column("status") == "enabled").order_by(self._column("id").asc())
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def list_filtered(
        self,
        query: BasePageQuery,
        *,
        status: str | None = None,
        event: str | None = None,
    ) -> ConcurrentStableList[SysWebhook]:
        """订阅分页查询（状态 / 事件筛选 + 统一排序；默认 `created_at DESC, id DESC`）。

        Args:
            query: 页码分页请求（含排序参数）。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选；返回行解析 JSON 复核）。

        Returns:
            ConcurrentStableList[SysWebhook]: 当前页订阅。
        """
        conditions = self._filter_conditions(status=status, event=event)
        sort = self._resolve_sort(query)
        if not sort:
            sort = ConcurrentStableList(
                (
                    SortSpec(field="created_at", direction=SortDirection.DESC),
                    SortSpec(field="id", direction=SortDirection.DESC),
                )
            )
        statement = self._apply_sort(self._select().where(*conditions), sort)
        statement = statement.limit(query.size).offset((query.page - 1) * query.size)
        rows = ConcurrentStableList((await self._session.execute(statement)).scalars().all())
        if event:
            return ConcurrentStableList(row for row in rows if event_in_events(row.events, event))
        return rows

    async def count_filtered(self, *, status: str | None = None, event: str | None = None) -> int:
        """订阅总数（与 `list_filtered` 同筛选口径）。

        Args:
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            int: 命中订阅数。
        """
        statement = (
            select(func.count())
            .select_from(SysWebhook)
            .where(*self._scope_where(), *self._filter_conditions(status=status, event=event))
        )
        return int((await self._session.execute(statement)).scalar_one())

    def _filter_conditions(self, *, status: str | None, event: str | None) -> ConcurrentStableList[ColumnElement[bool]]:
        """构造筛选条件（状态精确 + 事件带引号精确匹配）。

        Args:
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            ConcurrentStableList[ColumnElement[bool]]: 条件列表。
        """
        conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
        if status:
            conditions.add(self._column("status") == status)
        if event:
            conditions.add(self._column("events").contains(f'"{event}"', autoescape=True))
        return conditions


class SysWebhookLogRepository(BaseDbRepository[SysWebhookLog]):
    """网络回调推送记录仓储（`sys_webhook_log`）。"""

    model = SysWebhookLog
    sortable_fields = ConcurrentStableSet({"id", "occurred_at", "status", "retry_count", "created_at"})

    async def list_filtered(
        self,
        query: BasePageQuery,
        *,
        webhook_id: int,
        status: str | None = None,
        event: str | None = None,
    ) -> ConcurrentStableList[SysWebhookLog]:
        """推送记录分页查询（订阅 / 状态 / 事件筛选；默认 `occurred_at DESC, id DESC`）。

        Args:
            query: 页码分页请求（含排序参数）。
            webhook_id: 订阅主键。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            ConcurrentStableList[SysWebhookLog]: 当前页推送记录。
        """
        conditions = self._filter_conditions(webhook_id=webhook_id, status=status, event=event)
        sort = self._resolve_sort(query)
        if not sort:
            sort = ConcurrentStableList(
                (
                    SortSpec(field="occurred_at", direction=SortDirection.DESC),
                    SortSpec(field="id", direction=SortDirection.DESC),
                )
            )
        statement = self._apply_sort(self._select().where(*conditions), sort)
        statement = statement.limit(query.size).offset((query.page - 1) * query.size)
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def count_filtered(self, *, webhook_id: int, status: str | None = None, event: str | None = None) -> int:
        """推送记录总数（与 `list_filtered` 同筛选口径）。

        Args:
            webhook_id: 订阅主键。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            int: 命中记录数。
        """
        statement = (
            select(func.count())
            .select_from(SysWebhookLog)
            .where(*self._scope_where(), *self._filter_conditions(webhook_id=webhook_id, status=status, event=event))
        )
        return int((await self._session.execute(statement)).scalar_one())

    def _filter_conditions(
        self, *, webhook_id: int, status: str | None, event: str | None
    ) -> ConcurrentStableList[ColumnElement[bool]]:
        """构造筛选条件（订阅精确 + 状态精确 + 事件精确）。

        Args:
            webhook_id: 订阅主键。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            ConcurrentStableList[ColumnElement[bool]]: 条件列表。
        """
        conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
        conditions.add(self._column("webhook_id") == webhook_id)
        if status:
            conditions.add(self._column("status") == status)
        if event:
            conditions.add(self._column("event") == event)
        return conditions
