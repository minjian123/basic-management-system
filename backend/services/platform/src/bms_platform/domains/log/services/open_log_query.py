"""开放接口调用日志查询服务（platform `log` 域，03_02）。

- 时间范围复用 `[audit_log]` 口径（默认回看 / 最大跨度 90203），与操作 / 登录日志一致；
- **只扫描台账 `status=active` 的开放调日志分片**（已归档分片物理表已删除，不纳入查询、不报错）；
- 租户强制过滤（调用方传当前租户主键），筛选精确匹配 + 排序白名单 + 分页；
- 统计按同一筛选集合全量汇总：`failed = status >= 400`、`failure_rate = failed / total`（无调用 0.0）、
  `avg_cost_time_ms` 仅计非空耗时（保留 2 位）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from bms_core.audit.query_range import resolve_query_range
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOG_TYPE_OPEN, month_key, month_shift
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import AuditLogSettings
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.models.platform.log import SHARD_STATUS_ACTIVE
from bms_platform.domains.log.schemas.open_log import (
    OpenLogItem,
    OpenLogQueryRequest,
    OpenLogQueryResult,
    OpenLogStats,
)

__all__ = ["OpenLogQueryService", "build_open_log_stats"]


def _utc_now() -> datetime:
    """当前 UTC naive 时间。"""
    return datetime.now(UTC).replace(tzinfo=None)


def build_open_log_stats(
    *, total_calls: int, failed_calls: int, cost_time_sum: int, cost_time_count: int
) -> OpenLogStats:
    """按原始合计构造统计契约。

    Args:
        total_calls: 调用总数。
        failed_calls: 失败调用数（`status >= 400`）。
        cost_time_sum: 耗时合计（毫秒）。
        cost_time_count: 带耗时记录条数。

    Returns:
        OpenLogStats: 统计契约（失败率 0~1、平均耗时保留 2 位）。
    """
    failure_rate = round(failed_calls / total_calls, 6) if total_calls else 0.0
    avg_cost_time_ms = round(cost_time_sum / cost_time_count, 2) if cost_time_count else 0.0
    return OpenLogStats(
        total_calls=total_calls,
        failed_calls=failed_calls,
        failure_rate=failure_rate,
        avg_cost_time_ms=avg_cost_time_ms,
    )


class OpenLogQueryService(BaseFrameworkObject):
    """开放接口调用日志只读查询（活跃分片 + 租户强制过滤 + 统计）。"""

    def __init__(
        self,
        session: DbSession,
        settings: AuditLogSettings,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        """初始化。

        Args:
            session: 平台库只读会话。
            settings: 审计日志参数（`[audit_log]`）。
            clock: 当前时钟（测试可注入）。
        """
        self._repo = LogShardRepository(session)
        self._settings = settings
        self._clock = clock

    async def query(self, req: OpenLogQueryRequest) -> OpenLogQueryResult:
        """按请求条件查询开放调用日志明细分页与统计。

        Args:
            req: 查询请求（租户主键 + 筛选 + 排序白名单 + 分页）。

        Returns:
            OpenLogQueryResult: 当前页明细与统计。

        Raises:
            LogTimeRangeExceededError: 结束早于开始或跨度超限（90203）。
            ParamError: 排序 / 结果筛选非法（模型已校验；服务层兜底）。
        """
        start, end = resolve_query_range(
            self._settings,
            req.occurred_from,
            req.occurred_to,
            now=self._clock(),
        )
        months = await self._active_months(start, end)
        if not months:
            return OpenLogQueryResult(
                list=ConcurrentStableList[OpenLogItem](),
                total=0,
                page=req.page,
                size=req.size,
                stats=build_open_log_stats(total_calls=0, failed_calls=0, cost_time_sum=0, cost_time_count=0),
            )
        tenant_id = int(str(req.tenant_id))
        rows, total = await self._repo.page_open(
            months,
            tenant_id=tenant_id,
            client_id=req.client_id,
            path=req.path,
            method=req.method,
            result=req.result,
            status=req.status,
            occurred_from=start,
            occurred_to=end,
            sort_by=req.sort_by,
            sort_order=req.sort_order,
            offset=(req.page - 1) * req.size,
            limit=req.size,
        )
        aggregate = await self._repo.aggregate_open(
            months,
            tenant_id=tenant_id,
            client_id=req.client_id,
            path=req.path,
            method=req.method,
            result=req.result,
            status=req.status,
            occurred_from=start,
            occurred_to=end,
        )
        stats = build_open_log_stats(
            total_calls=aggregate.total_calls,
            failed_calls=aggregate.failed_calls,
            cost_time_sum=aggregate.cost_time_sum,
            cost_time_count=aggregate.cost_time_count,
        )
        items = ConcurrentStableList(OpenLogItem.model_validate(dict(row)) for row in rows)
        return OpenLogQueryResult(list=items, total=total, page=req.page, size=req.size, stats=stats)

    async def _active_months(self, start: datetime, end: datetime) -> ConcurrentStableList[str]:
        """取落在查询时间窗（前后各扩一月）内的活跃分片月份（跳过已归档）。

        Args:
            start: 起始时间（UTC naive）。
            end: 结束时间（UTC naive）。

        Returns:
            ConcurrentStableList[str]: 活跃分片月份（升序）。
        """
        lower = month_shift(month_key(start), -1)
        upper = month_shift(month_key(end), 1)
        return ConcurrentStableList(
            row.shard_month
            for row in await self._repo.ledger(LOG_TYPE_OPEN)
            if row.status == SHARD_STATUS_ACTIVE and lower <= row.shard_month <= upper
        )
