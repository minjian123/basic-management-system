"""回收站域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：软删除数据本体复用各业务表的 `deleted_at` 列，`sys_recycle_log` 由初始化通道建好；
- **只写自己的行**：软删行按用例命名空间派生自然键（角色码 / 图标键），清理批次 `batch_key` 带 uuid；
- **写入即提交**：服务与端点另开会话读取，未提交的行它们看不到。

超期清理的删除条件是「`deleted_at` 早于现在 − 保留天数」，正常测试数据（删除时刻为当前）永不命中；
需要验证「被清除」的用例由 `days_ago()` 造**明确早于阈值**的行，且只断言「不再存在」这一状态性质
（并行档里其他 worker 的清理作业可能抢先处置，不能断言「本次删了 N 条」）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from bms_core.db.session import DbSession
from bms_core.models.base import BaseModel
from bms_core.models.platform.recycle import (
    RECYCLE_LOG_STATUS_RUNNING,
    SysRecycleLog,
)

__all__ = [
    "days_ago",
    "mark_deleted",
    "seed_recycle_log",
    "utc_now",
]


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内存储口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def days_ago(days: int) -> datetime:
    """当前时刻往前 N 天（UTC naive）。

    Args:
        days: 天数（正数表示过去）。

    Returns:
        datetime: 过去的时刻。
    """
    return utc_now() - timedelta(days=days)


async def mark_deleted(session: DbSession, row: BaseModel, *, at: datetime | None = None) -> BaseModel:
    """把一行标记为软删除并提交（只动本用例自造的行）。

    Args:
        session: 行所属库的会话。
        row: 待软删的 ORM 行。
        at: 删除时刻（None 取当前时刻；验证「超期清除」时传 `days_ago(40)`）。

    Returns:
        BaseModel: 同一行（已提交）。
    """
    row.deleted_at = at if at is not None else utc_now()
    session.add(row)
    await session.commit()
    return row


async def seed_recycle_log(
    session: DbSession,
    *,
    table_name: str,
    batch_key: str | None = None,
    status: str = RECYCLE_LOG_STATUS_RUNNING,
    retention_days: int = 30,
    cutoff_at: datetime | None = None,
    deleted_count: int = 0,
    cost_time: int | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    error_msg: str | None = None,
    detail: str | None = None,
) -> SysRecycleLog:
    """造一条清理批次记录（租户库）并提交。

    `batch_key` 缺省带 uuid 后缀，与唯一约束 `(batch_key, table_name, deleted_at)` 天然不撞。

    Args:
        session: 租户库会话。
        table_name: 被清理的逻辑表名。
        batch_key: 批次键（None 时自动派生）。
        status: 状态（`running` / `success` / `failed`）。
        retention_days: 本次采用的保留天数。
        cutoff_at: 清理截止时刻（None 取当前时刻）。
        deleted_count: 物理删除条数。
        cost_time: 耗时（毫秒）。
        started_at: 开始时间（None 取当前时刻）。
        finished_at: 结束时间。
        error_msg: 失败摘要。
        detail: 明细 JSON。

    Returns:
        SysRecycleLog: 已落库的批次记录。
    """
    now = utc_now()
    row = SysRecycleLog(
        batch_key=batch_key if batch_key is not None else f"seed:{uuid4().hex}",
        table_name=table_name,
        status=status,
        retention_days=retention_days,
        cutoff_at=cutoff_at if cutoff_at is not None else now,
        deleted_count=deleted_count,
        cost_time=cost_time,
        started_at=started_at if started_at is not None else now,
        finished_at=finished_at,
        error_msg=error_msg,
        detail=detail,
    )
    session.add(row)
    await session.commit()
    return row
