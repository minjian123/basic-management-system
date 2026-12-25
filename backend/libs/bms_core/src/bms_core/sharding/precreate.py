"""分片表预创建（阶段十三 02_03）：按分片注册表已启用项驱动的通用编排。

- 只枚举 `shard_table_records()` 中 `status == enabled` 的登记项（`planned` 预留项不预创建）；
- 月份计划复用 `bms_core.sharding.months`（当月 + 提前 N 月，负数按 0 夹取）；
- 建表动作以异步回调注入（返回 `True` = 本次新建、`False` = 已存在，失败抛异常），
  本模块不依赖审计域 / 数据库会话 / 指标实现，供各归属域注入自己的执行器复用；
- 失败隔离按类型逐个处理：某类型某月失败记录一条失败项并跳过该类型剩余月份，继续其他类型；
- 结果以冻结值对象返回（类型 / 月份 / 新建 / 已存在 / 失败计数与失败摘要），供平台入口、
  内部端点与内置任务摘要使用。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.objects import BaseValueObject
from bms_core.sharding.months import month_key, month_shift
from bms_core.sharding.registry import (
    SHARD_STATUS_ENABLED,
    ShardTableRecord,
    render_physical_table,
    shard_table_records,
)

__all__ = [
    "SHARD_PRECREATE_CREATED",
    "SHARD_PRECREATE_EXISTING",
    "SHARD_PRECREATE_FAILED",
    "ShardEnsureTable",
    "ShardPrecreateItem",
    "ShardPrecreateReport",
    "enabled_shard_records",
    "precreate_enabled_shards",
    "precreate_months",
]

SHARD_PRECREATE_CREATED = "created"
"""预创建结果：本次新建物理表并登记台账。"""

SHARD_PRECREATE_EXISTING = "existing"
"""预创建结果：台账已存在（幂等短路 / 并发冲突视为已存在）。"""

SHARD_PRECREATE_FAILED = "failed"
"""预创建结果：该类型该月建表或台账失败（单类型失败不影响其他类型）。"""

_ERROR_MAX_CHARS = 200
"""失败摘要长度上限（避免原始数据库异常文本撑爆摘要 / 结果字段）。"""

ShardEnsureTable = Callable[[ShardTableRecord, str], Awaitable[bool]]
"""建表单月回调：返回 `True` = 本次新建、`False` = 已存在；失败抛异常。"""


def _utc_now() -> datetime:
    """当前 UTC naive 时间（缺省时钟）。"""
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class ShardPrecreateItem(BaseValueObject):
    """单个已启用类型在某月的预创建结果（冻结值对象）。"""

    logical_table: str
    """逻辑表名（分片注册表登记值）。"""

    month: str
    """月份键（`yyyyMM`）。"""

    physical_table: str
    """物理表名（注册表模板渲染结果）。"""

    outcome: str
    """结果（`created` / `existing` / `failed`）。"""

    error: str = ""
    """失败摘要（仅 `failed` 非空；截断至 200 字符以内）。"""


@dataclass(frozen=True)
class ShardPrecreateReport(BaseValueObject):
    """通用预创建汇总报告（冻结值对象；嵌套集合不可变）。"""

    types: ConcurrentStableFrozenList[str]
    """本次纳入的已启用逻辑表（分片注册表顺序）。"""

    months: ConcurrentStableFrozenList[str]
    """计划月份（升序：当月 + 提前月）。"""

    items: ConcurrentStableFrozenList[ShardPrecreateItem]
    """逐项结果（类型外层、月份内层；失败类型至多一条失败项）。"""

    @property
    def created_count(self) -> int:
        """本次新建项计数。"""
        return sum(1 for item in self.items if item.outcome == SHARD_PRECREATE_CREATED)

    @property
    def existing_count(self) -> int:
        """已存在项计数。"""
        return sum(1 for item in self.items if item.outcome == SHARD_PRECREATE_EXISTING)

    @property
    def failed_count(self) -> int:
        """失败项计数（按失败项计，单类型至多一条）。"""
        return sum(1 for item in self.items if item.outcome == SHARD_PRECREATE_FAILED)

    @property
    def has_failures(self) -> bool:
        """是否存在失败项。"""
        return self.failed_count > 0

    def failure_summary(self) -> str:
        """失败项摘要（`类型@月份（错误摘要）` 以中文分号连接；无失败返回空串）。

        Returns:
            str: 失败摘要文本。
        """
        return "；".join(
            f"{item.logical_table}@{item.month}（{item.error}）"
            for item in self.items
            if item.outcome == SHARD_PRECREATE_FAILED
        )


def enabled_shard_records() -> ConcurrentStableList[ShardTableRecord]:
    """取分片注册表已启用记录（`status == enabled`，注册表插入序）。

    Returns:
        ConcurrentStableList[ShardTableRecord]: 已启用登记记录（`planned` 预留项不在内）。
    """
    return ConcurrentStableList(record for record in shard_table_records() if record.status == SHARD_STATUS_ENABLED)


def precreate_months(
    months_ahead: int = 1, *, clock: Callable[[], datetime] | None = None
) -> ConcurrentStableList[str]:
    """计算预创建月份（当月 + 未来 `months_ahead` 月，升序；负数按 0 夹取）。

    Args:
        months_ahead: 提前月数（0 = 仅当月）。
        clock: 当前时钟（缺省为当前 UTC naive 时间）。

    Returns:
        ConcurrentStableList[str]: 月份键（`yyyyMM`，升序）。
    """
    current = month_key(clock() if clock is not None else _utc_now())
    return ConcurrentStableList(month_shift(current, offset) for offset in range(0, max(0, months_ahead) + 1))


async def precreate_enabled_shards(
    ensure_table: ShardEnsureTable,
    *,
    months_ahead: int = 1,
    clock: Callable[[], datetime] | None = None,
) -> ShardPrecreateReport:
    """按分片注册表已启用项执行预创建编排（类型外层、月份内层，单类型失败隔离）。

    Args:
        ensure_table: 建表单月回调（返回 `True` = 本次新建、`False` = 已存在；失败抛异常）。
        months_ahead: 提前月数（0 = 仅当月；负数按 0 夹取）。
        clock: 当前时钟（缺省为当前 UTC naive 时间）。

    Returns:
        ShardPrecreateReport: 类型 / 月份 / 逐项结果与新建 / 已存在 / 失败计数。
    """
    months = precreate_months(months_ahead, clock=clock)
    records = enabled_shard_records()
    items: ConcurrentStableList[ShardPrecreateItem] = ConcurrentStableList()
    for record in records:
        for month in months:
            physical = ""
            try:
                physical = render_physical_table(record, month)
                created = await ensure_table(record, month)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:_ERROR_MAX_CHARS]
                items.add(
                    ShardPrecreateItem(
                        logical_table=record.logical_table,
                        month=month,
                        physical_table=physical,
                        outcome=SHARD_PRECREATE_FAILED,
                        error=error,
                    )
                )
                break
            items.add(
                ShardPrecreateItem(
                    logical_table=record.logical_table,
                    month=month,
                    physical_table=physical,
                    outcome=SHARD_PRECREATE_CREATED if created else SHARD_PRECREATE_EXISTING,
                )
            )
    return ShardPrecreateReport(
        types=ConcurrentStableFrozenList(record.logical_table for record in records),
        months=ConcurrentStableFrozenList(months),
        items=ConcurrentStableFrozenList(items),
    )
