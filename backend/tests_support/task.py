"""任务调度域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：`sys_task` / `sys_task_log` 由初始化通道建在**租户库**，本模块只造用例自己的行；
- **只写自己的行**：任务代码与任务名一律由用例按命名空间派生（唯一约束含 `deleted_at`，
  PostgreSQL 下 `NULL` 互不相等不会拦重复，故不能靠约束兜底）；
- **写入即提交**：服务与端点另开事务读取，未提交的行它们看不到。

执行体缺省取内置清单里的真实路径（`bms_core.tasks.builtin:*`，在装配态白名单内），
用例需要「白名单外」形态时自行传 `handler`。
"""

from __future__ import annotations

from datetime import UTC, datetime

from bms_core.db.session import DbSession
from bms_core.models.platform.task import (
    TASK_RUN_RUNNING,
    TASK_STATUS_ENABLED,
    TASK_TRIGGER_MANUAL,
    SysTask,
    SysTaskLog,
)

__all__ = ["DEFAULT_HANDLER", "seed_task", "seed_task_log", "utc_now"]

DEFAULT_HANDLER = "bms_core.tasks.builtin:run_cleanup_export_artifacts"
"""缺省执行体（内置清单内、装配态白名单前缀 `bms_core.tasks.builtin` 命中）。"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内存储口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


async def seed_task(
    session: DbSession,
    *,
    code: str,
    name: str,
    handler: str = DEFAULT_HANDLER,
    cron: str | None = None,
    args: str | None = None,
    status: str = TASK_STATUS_ENABLED,
    remark: str | None = None,
    next_run_at: datetime | None = None,
    last_run_at: datetime | None = None,
) -> SysTask:
    """造一条任务定义并提交（租户库）。

    Args:
        session: 租户库会话。
        code: 任务代码（调用方按命名空间派生）。
        name: 任务名（调用方按命名空间派生）。
        handler: 执行体点分路径。
        cron: 调度表达式（None = 仅手动触发）。
        args: 参数原文（JSON 对象或数组；None = 无参）。
        status: 状态（`enabled` / `disabled`）。
        remark: 备注。
        next_run_at: 下次到期时间。
        last_run_at: 最近派发时间。

    Returns:
        SysTask: 已落库的任务行。
    """
    row = SysTask(
        code=code,
        name=name,
        handler=handler,
        cron=cron,
        args=args,
        status=status,
        enabled=status == TASK_STATUS_ENABLED,
        remark=remark,
        next_run_at=next_run_at,
        last_run_at=last_run_at,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_task_log(
    session: DbSession,
    *,
    task_id: int,
    status: str = TASK_RUN_RUNNING,
    run_id: str | None = None,
    trigger_source: str = TASK_TRIGGER_MANUAL,
    retry_count: int = 0,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    cost_time: int | None = None,
    result: str | None = None,
    error_msg: str | None = None,
) -> SysTaskLog:
    """造一条任务执行记录并提交（租户库）。

    Args:
        session: 租户库会话。
        task_id: 任务定义主键。
        status: 执行状态（`running` / `success` / `failed` / `skipped`）。
        run_id: 本次执行标识。
        trigger_source: 触发来源（`schedule` / `manual`）。
        retry_count: 已重试次数。
        started_at: 开始时间。
        finished_at: 结束时间。
        cost_time: 耗时（毫秒）。
        result: 成功输出摘要。
        error_msg: 错误摘要。

    Returns:
        SysTaskLog: 已落库的执行记录。
    """
    row = SysTaskLog(
        task_id=task_id,
        run_id=run_id,
        trigger_source=trigger_source,
        status=status,
        retry_count=retry_count,
        started_at=started_at,
        finished_at=finished_at,
        cost_time=cost_time,
        result=result,
        error_msg=error_msg,
    )
    session.add(row)
    await session.commit()
    return row
