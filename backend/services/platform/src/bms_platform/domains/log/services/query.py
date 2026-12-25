"""审计日志查询服务：时间范围收敛、分片路由与详情（06_01）。

- **默认范围**：未给时间范围时回看 `[audit_log].query_default_days` 天；单次跨度超
  `[audit_log].max_query_days` 按参数非法（`90203`）。
- **分片路由**：取台账中落在 `[起始月-1, 结束月+1]` 的分片（覆盖跨月写入延迟），`UNION ALL` 查询。
- **详情**：由雪花 ID 反解写入月份，直接定位单一分片；台账无该分片 / 记录不存在 → `90201` / `90301`。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from bms_core.audit.query_range import resolve_query_range
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import AuditLogSettings
from bms_core.core.exceptions import (
    LoginLogNotFoundError,
    OperationLogNotFoundError,
)
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics
from bms_core.sharding.query import ShardQuerySpec
from bms_platform.domains.log.repositories.shard import LogShardRepository
from bms_platform.domains.log.schema import (
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPERATION,
    LOGIC_TABLES,
    shard_of_id,
)

__all__ = ["LoginLogQueryService", "OperationLogQueryService"]


def _utc_now() -> datetime:
    """当前 UTC naive 时间。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _range(
    settings: AuditLogSettings,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
    *,
    now: datetime,
) -> tuple[datetime, datetime]:
    """收敛查询时间范围并校验跨度。

    Args:
        settings: 审计日志参数。
        occurred_from: 起始时间（可空）。
        occurred_to: 结束时间（可空）。
        now: 当前时间（UTC naive）。

    Returns:
        tuple[datetime, datetime]: （起始, 结束）。

    Raises:
        LogTimeRangeExceededError: 跨度超过 `max_query_days`（90203）。
    """
    return resolve_query_range(settings, occurred_from, occurred_to, now=now)


class _BaseLogQueryService(BaseFrameworkObject):
    """查询服务公共段（范围收敛 / 分片集合计算）。"""

    log_type: str

    def __init__(
        self,
        session: DbSession,
        settings: AuditLogSettings,
        *,
        clock: Callable[[], datetime] = _utc_now,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化。

        Args:
            session: 平台库只读会话。
            settings: 审计日志参数。
            clock: 当前时钟（测试可注入）。
            metrics: 指标器（可选；None = 不记拒绝计数）。
        """
        self._repo = LogShardRepository(session, metrics=metrics)
        self._settings = settings
        self._clock = clock


class OperationLogQueryService(_BaseLogQueryService):
    """操作日志查询。"""

    log_type = LOG_TYPE_OPERATION

    async def page(
        self,
        *,
        user_id: int | None,
        module: str | None,
        action: str | None,
        status: int | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
        page: int,
        size: int,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """分页查询操作日志。

        Args:
            user_id: 操作人主键。
            module: 模块（精确）。
            action: 动作（精确）。
            status: HTTP 状态码。
            occurred_from: 事件时间下界。
            occurred_to: 事件时间上界。
            page: 页码（从 1 起）。
            size: 每页条数。

        Returns:
            tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]: （当前页, 总数）。
        """
        start, end = _range(self._settings, occurred_from, occurred_to, now=self._clock())
        spec = ShardQuerySpec(
            logical_table=LOGIC_TABLES[LOG_TYPE_OPERATION],
            occurred_from=start,
            occurred_to=end,
            page=page,
            size=size,
        )
        return await self._repo.page_operation(
            spec,
            user_id=user_id,
            module=module,
            action=action,
            status=status,
        )

    async def detail(self, record_id: int) -> ConcurrentStableDict[str, object]:
        """操作日志详情。

        Args:
            record_id: 主键（雪花 ID）。

        Returns:
            ConcurrentStableDict[str, object]: 行值。

        Raises:
            OperationLogNotFoundError: 分片 / 记录不存在（90201）。
        """
        month = shard_of_id(record_id)
        months = await self._repo.months_between(LOG_TYPE_OPERATION, month, month)
        if not months:
            raise OperationLogNotFoundError()
        row = await self._repo.get(LOG_TYPE_OPERATION, record_id, month=month)
        if row is None:
            raise OperationLogNotFoundError()
        return row


class LoginLogQueryService(_BaseLogQueryService):
    """登录日志查询。"""

    log_type = LOG_TYPE_LOGIN

    async def page(
        self,
        *,
        username: str | None,
        status: str | None,
        ip: str | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
        page: int,
        size: int,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """分页查询登录日志。

        Args:
            username: 登录名（模糊）。
            status: 结果（success / failed）。
            ip: 客户端 IP（精确）。
            occurred_from: 事件时间下界。
            occurred_to: 事件时间上界。
            page: 页码（从 1 起）。
            size: 每页条数。

        Returns:
            tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]: （当前页, 总数）。
        """
        start, end = _range(self._settings, occurred_from, occurred_to, now=self._clock())
        spec = ShardQuerySpec(
            logical_table=LOGIC_TABLES[LOG_TYPE_LOGIN],
            occurred_from=start,
            occurred_to=end,
            page=page,
            size=size,
        )
        return await self._repo.page_login(
            spec,
            username=username,
            status=status,
            ip=ip,
        )

    async def detail(self, record_id: int) -> ConcurrentStableDict[str, object]:
        """登录日志详情。

        Args:
            record_id: 主键（雪花 ID）。

        Returns:
            ConcurrentStableDict[str, object]: 行值。

        Raises:
            LoginLogNotFoundError: 分片 / 记录不存在（90301）。
        """
        month = shard_of_id(record_id)
        months = await self._repo.months_between(LOG_TYPE_LOGIN, month, month)
        if not months:
            raise LoginLogNotFoundError()
        row = await self._repo.get(LOG_TYPE_LOGIN, record_id, month=month)
        if row is None:
            raise LoginLogNotFoundError()
        return row
