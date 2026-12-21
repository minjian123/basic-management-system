"""流程定时事件扫描作业（`workflow.event.scan`，03_05）。

- 工作流 worker 消费者执行：按 `[workflow]` 配置的批大小与保留期扫描到期定时等待行；
- 默认在作业运行时构造引擎编排服务（会话 / 线程池 / 快照编解码 / 审批人解析 / 发件箱 / 分布式锁）；
- 支持注入服务工厂供单测替身；结果输出扫描 / 触发 / 跳过 / 过期 / 失败 / 清理计数。
"""

# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, cast

from bms_core.config.http import HttpConfigSource
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.client import build_service_client
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.lock.base import BaseDistributedLock
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.lock.redis import RedisDistributedLock
from bms_core.outbox.store import SqlOutboxStore
from bms_core.servicecall.base import BaseServiceClient
from bms_core.servicecall.null import NullServiceClient
from bms_workflow.domains.workflow.services.assignee.clients import AssigneeCapabilityGateway
from bms_workflow.domains.workflow.services.assignee.resolver import WorkflowAssigneeResolver
from bms_workflow.domains.workflow.services.engine.engine_service import SessionOpener, WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.options import WorkflowEngineOptions
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.engine.timeout import WorkflowTimeoutPolicy
from bms_workflow.domains.workflow.services.event.service import WorkflowEventService
from bms_workflow.domains.workflow.services.service_task.builtin import default_service_task_registry
from bms_workflow.domains.workflow.services.service_task.executor import ServiceTaskExecutor

__all__ = ["WorkflowEventScanJob", "build_event_service_for_job"]

ServiceFactory = Callable[[JobContext, Settings], AbstractAsyncContextManager[WorkflowEventService]]
"""作业事件服务工厂：输入上下文与配置，产出异步上下文管理器（退出负责资源释放）。"""


def _lock_of(settings: Settings) -> BaseDistributedLock:
    """按配置构造分布式锁实现（作业进程无应用插件注册表，直接按 provider 选择）。

    Args:
        settings: 应用配置。

    Returns:
        BaseDistributedLock: 分布式锁实现。
    """
    provider = settings.distributed_lock.provider
    if provider == "redis":
        return RedisDistributedLock(url=settings.redis.url)
    if provider == "memory":
        return MemoryDistributedLock()
    return NullDistributedLock()


async def _service_client_or_null() -> BaseServiceClient:
    """构造服务间调用客户端；未启用时回落空实现（审批人解析将显式失败）。

    Returns:
        BaseServiceClient: 服务间调用客户端。
    """
    try:
        return build_service_client()
    except ServiceUnavailableError:
        return NullServiceClient()


@asynccontextmanager
async def _open_built_service(ctx: JobContext, settings: Settings) -> AsyncGenerator[WorkflowEventService]:
    """构造作业侧事件服务并管理资源释放。

    Args:
        ctx: 作业执行上下文（取库键）。
        settings: 应用配置。

    Yields:
        WorkflowEventService: 事件编排服务（含引擎编排依赖）。
    """
    ensure_job_plugins(settings)
    engine_options = WorkflowEngineOptions.from_selection(settings.workflow_engine.options)
    registry = EngineRegistry(EngineFactory(settings))
    session_factory = SessionFactory()
    db_key = ctx.db_key

    def open_sessions() -> AbstractAsyncContextManager[object]:
        return session_scope(registry, db_key=db_key, factory=session_factory)

    runner = AsyncThreadRunner(max_workers=engine_options.max_workers)
    lock = _lock_of(settings)
    service_client = await _service_client_or_null()
    try:
        gateway = AssigneeCapabilityGateway(client=service_client)
        service_tasks = ServiceTaskExecutor(
            registry=default_service_task_registry(),
            client=service_client,
            metrics=None,
        )
        engine = WorkflowEngineService(
            sessions=cast("SessionOpener", open_sessions),
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=engine_options.timeout_seconds,
            assignee_resolver=WorkflowAssigneeResolver(gateway=gateway),
            capability_gateway=gateway,
            metrics=None,
            outbox=SqlOutboxStore(contract_mode=settings.event.contract_mode),
            idempotency=None,
            lock=lock,
            service_tasks=service_tasks,
            timeout_policy=WorkflowTimeoutPolicy(HttpConfigSource(client=service_client)),
        )
        event_service = WorkflowEventService(
            engine=engine,
            max_matches=settings.workflow_options.event_trigger_max_matches,
        )
        yield event_service
    finally:
        await runner.aclose()
        for resource in (lock, service_client):
            close = getattr(resource, "aclose", None)
            if callable(close):
                await cast("Any", close)()
        await registry.aclose()


def build_event_service_for_job(
    ctx: JobContext,
    settings: Settings,
) -> AbstractAsyncContextManager[WorkflowEventService]:
    """默认作业事件服务工厂（测试可替换/包装）。

    Args:
        ctx: 作业执行上下文。
        settings: 应用配置。

    Returns:
        AbstractAsyncContextManager[WorkflowEventService]: 事件服务异步上下文。
    """
    return _open_built_service(ctx, settings)


class WorkflowEventScanJob(BaseJobHandler):
    """流程定时事件到期扫描作业（`workflow.event.scan`）。"""

    job_type = "workflow.event.scan"
    description = "扫描到期流程定时事件并推进等待中的流程实例（workflow 域）"

    def __init__(self, *, service_factory: ServiceFactory | None = None) -> None:
        """初始化作业处理器。

        Args:
            service_factory: 可选服务工厂（单测注入替身；缺省使用默认构造）。
        """
        self._service_factory = service_factory

    async def run(self, ctx: JobContext) -> JobResult:
        """执行一轮定时事件扫描并按摘要返回作业结果。

        Args:
            ctx: 执行上下文。

        Returns:
            JobResult: 成功带扫描摘要；存在失败项时返回可重试失败（保留摘要）。
        """
        settings = get_settings()
        factory: ServiceFactory = (
            self._service_factory if self._service_factory is not None else build_event_service_for_job
        )
        async with factory(ctx, settings) as service:
            summary = await service.scan_due_timers(
                job_ref=str(ctx.job_id),
                limit=settings.workflow_options.event_scan_batch_size,
                retention_days=settings.workflow_options.event_retention_days,
            )
        output: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        output.set("scanned", summary.scanned)
        output.set("triggered", summary.triggered)
        output.set("skipped", summary.skipped)
        output.set("expired", summary.expired)
        output.set("failed", summary.failed)
        output.set("cleaned", summary.cleaned)
        message = (
            f"定时事件扫描完成：扫描 {summary.scanned} / 触发 {summary.triggered} / 跳过 {summary.skipped}"
            f" / 过期 {summary.expired} / 失败 {summary.failed} / 清理 {summary.cleaned}"
        )
        if summary.failed > 0:
            return JobResult.failed(message, retryable=True, output=output)
        return JobResult.success(output, message=message)
