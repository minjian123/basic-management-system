"""待办超时提醒扫描作业（`workflow.task.scan`，04_02）。

- 工作流 worker 消费者执行：按 `[workflow]` 配置的批大小与保留期扫描到期未处理待办；
- 默认在作业运行时构造提醒服务（会话 / 发件箱）；支持注入服务工厂供单测替身；
- 结果输出扫描 / 提醒 / 跳过 / 失败 / 清理计数，存在失败时返回可重试失败。
"""

# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.outbox.store import SqlOutboxStore
from bms_workflow.domains.workflow.services.engine.engine_service import SessionOpener
from bms_workflow.domains.workflow.services.reminder.service import WorkflowTaskReminderService

__all__ = ["WorkflowTaskScanJob", "build_reminder_service_for_job"]

ServiceFactory = Callable[[JobContext, Settings], AbstractAsyncContextManager[WorkflowTaskReminderService]]
"""作业提醒服务工厂：输入上下文与配置，产出异步上下文管理器（退出负责资源释放）。"""


@asynccontextmanager
async def _open_built_service(ctx: JobContext, settings: Settings) -> AsyncGenerator[WorkflowTaskReminderService]:
    """构造作业侧提醒服务并管理资源释放。

    Args:
        ctx: 作业执行上下文（取库键）。
        settings: 应用配置（发件箱契约模式）。

    Yields:
        WorkflowTaskReminderService: 待办超时提醒服务。
    """
    ensure_job_plugins(settings)
    registry = EngineRegistry(EngineFactory(settings))
    session_factory = SessionFactory()
    db_key = ctx.db_key

    def open_sessions() -> AbstractAsyncContextManager[object]:
        return session_scope(registry, db_key=db_key, factory=session_factory)

    try:
        service = WorkflowTaskReminderService(
            sessions=cast("SessionOpener", open_sessions),
            outbox=SqlOutboxStore(contract_mode=settings.event.contract_mode),
            metrics=None,
        )
        yield service
    finally:
        await registry.aclose()


def build_reminder_service_for_job(
    ctx: JobContext,
    settings: Settings,
) -> AbstractAsyncContextManager[WorkflowTaskReminderService]:
    """默认作业提醒服务工厂（测试可替换 / 包装）。

    Args:
        ctx: 作业执行上下文。
        settings: 应用配置。

    Returns:
        AbstractAsyncContextManager[WorkflowTaskReminderService]: 提醒服务异步上下文。
    """
    return _open_built_service(ctx, settings)


class WorkflowTaskScanJob(BaseJobHandler):
    """待办超时提醒扫描作业（`workflow.task.scan`）。"""

    job_type = "workflow.task.scan"
    description = "扫描到期未处理待办并发送超时提醒（workflow 域）"

    def __init__(self, *, service_factory: ServiceFactory | None = None) -> None:
        """初始化作业处理器。

        Args:
            service_factory: 可选服务工厂（单测注入替身；缺省使用默认构造）。
        """
        self._service_factory = service_factory

    async def run(self, ctx: JobContext) -> JobResult:
        """执行一轮待办超时扫描并按摘要返回作业结果。

        Args:
            ctx: 执行上下文。

        Returns:
            JobResult: 成功带扫描摘要；存在失败项时返回可重试失败（保留摘要）。
        """
        settings = get_settings()
        factory: ServiceFactory = (
            self._service_factory if self._service_factory is not None else build_reminder_service_for_job
        )
        tenant_id = str(ctx.tenant_id) if ctx.tenant_id is not None else None
        async with factory(ctx, settings) as service:
            summary = await service.scan_due_tasks(
                job_ref=str(ctx.job_id),
                tenant_id=tenant_id,
                limit=settings.workflow_options.task_scan_batch_size,
                retention_days=settings.workflow_options.task_reminder_retention_days,
            )
        output: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        output.set("scanned", summary.scanned)
        output.set("reminded", summary.reminded)
        output.set("skipped", summary.skipped)
        output.set("failed", summary.failed)
        output.set("cleaned", summary.cleaned)
        message = (
            f"待办超时扫描完成：扫描 {summary.scanned} / 提醒 {summary.reminded} / 跳过 {summary.skipped}"
            f" / 失败 {summary.failed} / 清理 {summary.cleaned}"
        )
        if summary.failed > 0:
            return JobResult.failed(message, retryable=True, output=output)
        return JobResult.success(output, message=message)
