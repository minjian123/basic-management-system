"""作业中心域造数与作业上下文助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：`sys_job_type` / `sys_job_monitor` 由初始化通道建在平台库，本模块只造用例自己的行；
- **只写自己的行**：`job_type` 一律由用例按命名空间派生（`sys_job_type` 的唯一约束不含 `deleted_at`，
  同键会直接撞唯一约束），`job_id` 用用例派生的雪花量级整数；
- **写入即提交**：服务与端点另开会话读取，未提交的行它们看不到。
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.db.session import DbSession
from bms_core.jobs.base import JobContext
from bms_core.jobs.client import JobInternalClient
from bms_core.models.platform.job import (
    JOB_TYPE_STATUS_ENABLED,
    SysJobMonitor,
    SysJobType,
)
from bms_core.servicecall.null import NullServiceClient

__all__ = [
    "RecordingJobInternalClient",
    "UnavailableJobInternalClient",
    "job_content_hash",
    "job_context",
    "seed_job_monitor",
    "seed_job_type",
    "utc_now",
]


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内存储口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def job_content_hash(job_type: str) -> str:
    """派生一个稳定的声明哈希（64 位十六进制）。

    只用于造数：真实哈希由 `JobCatalogService.sync` 按声明要素计算，用例需要「内容未变」时
    复用同一派生值即可得到 unchanged 分支。

    Args:
        job_type: 作业类型。

    Returns:
        str: 64 位十六进制哈希。
    """
    return hashlib.sha256(f"seed:{job_type}".encode()).hexdigest()


async def seed_job_type(
    session: DbSession,
    *,
    job_type: str,
    service_key: str = "platform",
    domain_key: str = "job",
    handler: str = "bms_platform.domains.job.jobs:JobMonitorConsumer",
    description: str = "测试作业类型",
    timeout_seconds: int = 60,
    max_attempts: int = 1,
    backoff_seconds: int = 0,
    concurrency: int = 1,
    payload_version: str = "1.0.0",
    status: str = JOB_TYPE_STATUS_ENABLED,
    source: str = "platform",
    content_hash: str | None = None,
) -> SysJobType:
    """造一条作业类型目录行（平台库）并提交。

    Args:
        session: 平台库会话。
        job_type: 作业类型（用例按命名空间派生；全局唯一）。
        service_key: 提供方服务键。
        domain_key: 提供方业务域。
        handler: 执行者点分路径。
        description: 说明。
        timeout_seconds: 单次执行超时。
        max_attempts: 最大执行次数。
        backoff_seconds: 退避基数。
        concurrency: 单租户并发上限。
        payload_version: 负载版本。
        status: 目录状态（`enabled` / `deprecated` / `retired`）。
        source: 声明来源（`platform` / `product`）。
        content_hash: 内容哈希（None 时按 `job_type` 派生）。

    Returns:
        SysJobType: 已落库的目录行。
    """
    row = SysJobType(
        job_type=job_type,
        service_key=service_key,
        domain_key=domain_key,
        handler=handler,
        description=description,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        backoff_seconds=backoff_seconds,
        concurrency=concurrency,
        payload_version=payload_version,
        status=status,
        source=source,
        content_hash=content_hash if content_hash is not None else job_content_hash(job_type),
    )
    session.add(row)
    await session.commit()
    return row


async def seed_job_monitor(
    session: DbSession,
    *,
    job_id: int,
    service_key: str = "platform",
    job_type: str = "platform.import.execute",
    tenant_id: int | None = None,
    status: str = "queued",
    progress_done: int = 0,
    progress_total: int | None = None,
    attempts: int = 0,
    error: str | None = None,
    submitted_at: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    last_event_at: datetime | None = None,
) -> SysJobMonitor:
    """造一条作业监控投影行（平台库）并提交。

    Args:
        session: 平台库会话。
        job_id: 作业标识（用例派生的雪花量级整数；全局唯一）。
        service_key: 提供方服务键。
        job_type: 作业类型。
        tenant_id: 租户主键（平台链为空）。
        status: 作业状态。
        progress_done: 已完成量。
        progress_total: 总量（None = 不确定进度）。
        attempts: 尝试次数。
        error: 错误摘要。
        submitted_at: 提交时刻。
        started_at: 开始时刻。
        finished_at: 终态时刻。
        last_event_at: 最近事件时刻（None 取当前时刻）。

    Returns:
        SysJobMonitor: 已落库的投影行。
    """
    row = SysJobMonitor(
        job_id=job_id,
        service_key=service_key,
        job_type=job_type,
        tenant_id=tenant_id,
        status=status,
        progress_done=progress_done,
        progress_total=progress_total,
        attempts=attempts,
        error=error,
        submitted_at=submitted_at,
        started_at=started_at,
        finished_at=finished_at,
        last_event_at=last_event_at if last_event_at is not None else utc_now(),
    )
    session.add(row)
    await session.commit()
    return row


def job_context(
    session: DbSession,
    *,
    job_id: int,
    job_type: str,
    db_key: str = "platform",
    service_key: str = "platform",
    payload: ConcurrentStableDict[str, object] | None = None,
    tenant_id: int | None = None,
    attempt: int = 1,
    max_attempts: int = 1,
    progress: ConcurrentStableList[tuple[int, int | None]] | None = None,
    errors: ConcurrentStableList[tuple[str, int | None, str | None, str | None]] | None = None,
    cancel_flag: ConcurrentStableList[bool] | None = None,
) -> JobContext:
    """构造一个直接绑定既有会话的作业上下文（回调全部是记录型）。

    为什么不用真消费者：作业执行体只依赖 `JobContext` 的四个注入回调，用例直接给回调即可
    覆盖「进度上报 / 取消检查 / 行级错误写入」三条交互，且会话仍是用例自己的真会话。

    Args:
        session: 作业所在库会话（handler 经 `ctx.session()` 拿到的就是它）。
        job_id: 作业标识。
        job_type: 作业类型。
        db_key: 作业所在库键。
        service_key: 提供方服务键。
        payload: 已解析负载（None = 空负载）。
        tenant_id: 租户主键（平台链为空）。
        attempt: 本次是第几次执行。
        max_attempts: 最大执行次数。
        progress: 进度记录（None = 新建一份并挂到上下文，用例可事后读）。
        errors: 行级错误记录（None = 新建一份）。
        cancel_flag: 取消标记（None = 未请求取消；用例 `append(True)` 即模拟批次边界取消）。

    Returns:
        JobContext: 作业执行上下文。
    """

    @asynccontextmanager
    async def _open() -> AsyncGenerator[DbSession]:
        yield session

    progress_rows = progress if progress is not None else ConcurrentStableList[tuple[int, int | None]]()
    error_rows = (
        errors if errors is not None else ConcurrentStableList[tuple[str, int | None, str | None, str | None]]()
    )
    flags = cancel_flag if cancel_flag is not None else ConcurrentStableList[bool]()

    async def _report(done: int, total: int | None) -> None:
        progress_rows.add((done, total))

    async def _check_cancel() -> bool:
        return bool(flags) and flags[-1]

    async def _write_error(
        message: str,
        *,
        row_no: int | None = None,
        column_key: str | None = None,
        item_ref: str | None = None,
    ) -> None:
        error_rows.add((message, row_no, column_key, item_ref))

    return JobContext(
        job_id=job_id,
        job_type=job_type,
        service_key=service_key,
        db_key=db_key,
        payload=payload if payload is not None else ConcurrentStableDict[str, object](),
        tenant_id=tenant_id,
        attempt=attempt,
        max_attempts=max_attempts,
        open_session=_open,
        progress_reporter=_report,
        cancel_checker=_check_cancel,
        error_writer=_write_error,
    )


class RecordingJobInternalClient(JobInternalClient):
    """作业内部契约客户端替身：只记录转发参数、返回固定状态，不发起服务间调用。

    为什么需要它：装配态 `[service_client].provider` 为空，真实构造即抛「服务间调用未启用」，
    取消 / 重试的业务主干（转发 + 状态回写）在端点上不可达；转发语义由本替身覆盖，
    「未启用时端点返回什么」另由一条真 HTTP 用例覆盖。
    """

    auto_register = False
    """非插件实现（仅用例内注入），不参与插件自动登记。"""

    def __init__(self, *, cancel_status: str = "canceled", retry_status: str = "retried") -> None:
        """初始化。

        Args:
            cancel_status: `cancel` 返回的状态。
            retry_status: `retry` 返回的状态。
        """
        super().__init__(NullServiceClient())
        self.cancel_calls = ConcurrentStableList[tuple[str, int, str | None, int | None]]()
        """取消转发记录 `(service_key, job_id, reason, tenant_id)`。"""
        self.retry_calls = ConcurrentStableList[tuple[str, int, int | None]]()
        """重试转发记录 `(service_key, job_id, tenant_id)`。"""
        self._cancel_status = cancel_status
        self._retry_status = retry_status

    async def cancel(
        self, *, service_key: str, job_id: int, reason: str | None = None, tenant_id: int | None = None
    ) -> str:
        """记录取消请求并返回固定状态。

        Args:
            service_key: 目标服务键。
            job_id: 作业主键。
            reason: 取消原因。
            tenant_id: 租户主键。

        Returns:
            str: 固定状态。
        """
        self.cancel_calls.add((service_key, job_id, reason, tenant_id))
        return self._cancel_status

    async def retry(self, *, service_key: str, job_id: int, tenant_id: int | None = None) -> str:
        """记录重试请求并返回固定状态。

        Args:
            service_key: 目标服务键。
            job_id: 作业主键。
            tenant_id: 租户主键。

        Returns:
            str: 固定状态。
        """
        self.retry_calls.add((service_key, job_id, tenant_id))
        return self._retry_status


class UnavailableJobInternalClient(JobInternalClient):
    """作业内部契约客户端替身：转发即失败（覆盖「下游不可用」分支）。

    与装配态 `[service_client].provider` 无关：测试装配实际解析到 `http`，真外呼会等待超时；
    失败语义由本替身直接给出，用例零外呼。
    """

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化（不持有真实客户端）。"""
        super().__init__(NullServiceClient())

    async def cancel(
        self, *, service_key: str, job_id: int, reason: str | None = None, tenant_id: int | None = None
    ) -> str:
        """取消一律失败。

        Args:
            service_key: 目标服务键。
            job_id: 作业主键。
            reason: 取消原因。
            tenant_id: 租户主键。

        Raises:
            ServiceUnavailableError: 恒失败。
        """
        del service_key, job_id, reason, tenant_id
        raise ServiceUnavailableError("服务间调用不可用（用例注入）")

    async def retry(self, *, service_key: str, job_id: int, tenant_id: int | None = None) -> str:
        """重试一律失败。

        Args:
            service_key: 目标服务键。
            job_id: 作业主键。
            tenant_id: 租户主键。

        Raises:
            ServiceUnavailableError: 恒失败。
        """
        del service_key, job_id, tenant_id
        raise ServiceUnavailableError("服务间调用不可用（用例注入）")
