"""网络回调订阅与推送记录仓储（`sys_webhook` / `sys_webhook_log`）。

- `SysWebhookRepository`：列表（状态 / 事件筛选，事件按带引号事件名 SQL LIKE 精确匹配 + 返回行 JSON
  解析复核）、创建 / 读取 / 更新 / 软删继承基类；`list_enabled` 供订阅匹配器按 `status=enabled`
  索引取启用订阅；
- `SysWebhookLogRepository`：按订阅 + 状态 / 事件筛选分页（默认 `occurred_at DESC, id DESC`）；
- 纯函数 `parse_events` / `event_in_events`：JSON 数组容错解析与事件名精确匹配（列表筛选与匹配器共用）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import ColumnElement, func, select, update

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


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，跨库统一口径）。

    Returns:
        datetime: 当前 UTC 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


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

    async def increment_fail_count(self, webhook_id: int) -> int | None:
        """原子累加订阅连续失败计数并返回最新值（未软删行）。

        Args:
            webhook_id: 订阅主键。

        Returns:
            int | None: 累加后的 `fail_count`；订阅不存在 / 已软删返回 None。
        """
        statement = (
            update(SysWebhook)
            .where(self._column("id") == webhook_id, self._column("deleted_at").is_(None))
            .values(fail_count=SysWebhook.fail_count + 1, version=SysWebhook.version + 1, updated_at=_utc_now())
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        if int(cast("Any", result).rowcount) != 1:
            return None
        query = select(SysWebhook.fail_count).where(
            self._column("id") == webhook_id, self._column("deleted_at").is_(None)
        )
        value = (await self._session.execute(query)).scalar_one_or_none()
        return None if value is None else int(value)

    async def reset_fail_count(self, webhook_id: int) -> None:
        """原子清零订阅连续失败计数（未软删行；不存在时无操作）。

        Args:
            webhook_id: 订阅主键。
        """
        statement = (
            update(SysWebhook)
            .where(self._column("id") == webhook_id, self._column("deleted_at").is_(None))
            .values(fail_count=0, version=SysWebhook.version + 1, updated_at=_utc_now())
            .execution_options(synchronize_session=False)
        )
        await self._session.execute(statement)

    async def disable_if_threshold(self, webhook_id: int, threshold: int) -> bool:
        """连续失败计数达阈值时原子停用订阅（仅当前启用订阅）。

        Args:
            webhook_id: 订阅主键。
            threshold: 自动停用阈值。

        Returns:
            bool: 本次确实由启用置为停用返回 True。
        """
        statement = (
            update(SysWebhook)
            .where(
                self._column("id") == webhook_id,
                self._column("status") == "enabled",
                self._column("fail_count") >= threshold,
                self._column("deleted_at").is_(None),
            )
            .values(status="disabled", version=SysWebhook.version + 1, updated_at=_utc_now())
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(cast("Any", result).rowcount) == 1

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

    async def find_active(self, webhook_id: int, event_id: str) -> SysWebhookLog | None:
        """按订阅 + 事件标识取未软删的活动推送记录（幂等查重兜底）。

        Args:
            webhook_id: 订阅主键。
            event_id: 事件标识（幂等键）。

        Returns:
            SysWebhookLog | None: 活动记录；不存在返回 None。
        """
        statement = self._select().where(
            self._column("webhook_id") == webhook_id,
            self._column("event_id") == event_id,
        )
        return (await self._session.execute(statement)).scalars().first()

    async def list_due(self, now: datetime, *, limit: int) -> ConcurrentStableList[SysWebhookLog]:
        """取到期待重试记录（`status=pending` 且 `next_retry_at <= now`）。

        Args:
            now: 当前时间（naive UTC）。
            limit: 单轮返回上限。

        Returns:
            ConcurrentStableList[SysWebhookLog]: 到期记录（按 `next_retry_at ASC, id ASC`）。
        """
        statement = (
            self._select()
            .where(
                self._column("status") == "pending",
                self._column("next_retry_at").is_not(None),
                self._column("next_retry_at") <= now,
            )
            .order_by(self._column("next_retry_at").asc(), self._column("id").asc())
            .limit(limit)
        )
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def claim_due(
        self,
        log_id: int,
        *,
        expected_version: int,
        lease_until: datetime,
    ) -> bool:
        """以条件更新抢占一条到期待重试记录（顺延租约并递增版本）。

        Args:
            log_id: 推送记录主键。
            expected_version: 读取时的乐观锁版本。
            lease_until: 租约到期时间（下次可被重新拾取的时间）。

        Returns:
            bool: 抢占成功返回 True。
        """
        statement = (
            update(SysWebhookLog)
            .where(
                self._column("id") == log_id,
                self._column("status") == "pending",
                self._column("version") == expected_version,
                self._column("deleted_at").is_(None),
            )
            .values(
                next_retry_at=lease_until,
                version=SysWebhookLog.version + 1,
                updated_at=_utc_now(),
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(cast("Any", result).rowcount) == 1

    async def settle(
        self,
        log_id: int,
        *,
        expected_version: int,
        status: str,
        retry_count: int,
        next_retry_at: datetime | None,
        error_msg: str | None,
    ) -> bool:
        """按记录主键 + 版本条件结算一次投递结果（匹配不到返回 False）。

        Args:
            log_id: 推送记录主键。
            expected_version: 当前乐观锁版本。
            status: 目标状态（pending / success / failed）。
            retry_count: 已重试次数。
            next_retry_at: 下次重试时间（终态为空）。
            error_msg: 最近失败摘要（成功为空）。

        Returns:
            bool: 结算成功返回 True；版本已变 / 记录不存在返回 False。
        """
        statement = (
            update(SysWebhookLog)
            .where(
                self._column("id") == log_id,
                self._column("version") == expected_version,
                self._column("deleted_at").is_(None),
            )
            .values(
                status=status,
                retry_count=retry_count,
                next_retry_at=next_retry_at,
                error_msg=error_msg,
                version=SysWebhookLog.version + 1,
                updated_at=_utc_now(),
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(cast("Any", result).rowcount) == 1

    async def count_pending(self) -> int:
        """取当前租户库未软删的待重试 / 待投递记录数（积压指标）。

        Returns:
            int: `status=pending` 的记录数。
        """
        statement = (
            select(func.count())
            .select_from(SysWebhookLog)
            .where(*self._scope_where(), self._column("status") == "pending")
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
