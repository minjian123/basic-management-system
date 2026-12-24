"""网络回调到期重试扫描作业（`open.webhook.retry`，阶段十 04_02）。

- 内置定时任务 `scan_webhook_retries` 每分钟提交本作业；
- 作业在 open 服务租户库上执行（`ctx.db_key` 反解租户编码 + `ctx.tenant_id` 组建后台租户上下文）；
- 按 `(status, next_retry_at)` 索引取到期 `pending` 记录，条件更新租约抢占后逐条重试投递；
- 单条结算失败不影响整批；基础设施异常原样上抛由作业中心按声明重试。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings, get_settings
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.tenant import TenantContext, parse_tenant_db_key
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.plugins import ensure_job_plugins
from bms_open.domains.open.services.webhook_push import (
    WEBHOOK_RETRY_BATCH_SIZE,
    WebhookEventDedup,
    WebhookPushService,
    make_config_loader,
    make_tenant_session_opener,
    resolve_optional_metrics,
    resolve_secret_cipher,
    resolve_webhook_sender,
    tenant_scope,
)

__all__ = [
    "OPEN_WEBHOOK_RETRY_JOB_TYPE",
    "WebhookRetryScanJob",
    "build_webhook_push_service_for_job",
]

OPEN_WEBHOOK_RETRY_JOB_TYPE = "open.webhook.retry"
"""作业类型（与 `deploy/registry/platform.toml` `[[jobs]]` 及 `bms_open.jobs` 声明一致）。"""

type ServiceFactory = Callable[[JobContext, Settings], AbstractAsyncContextManager[WebhookPushService]]
"""作业推送服务工厂：输入上下文与配置，产出异步上下文管理器（退出负责资源释放）。"""


def _tenant_from_ctx(ctx: JobContext) -> TenantContext:
    """由作业上下文组建后台租户上下文（库键反解租户编码）。

    Args:
        ctx: 作业执行上下文。

    Returns:
        TenantContext: 租户上下文。
    """
    code = parse_tenant_db_key(ctx.db_key)
    return TenantContext(
        code=code,
        db_key=ctx.db_key,
        name=code,
        tenant_id=ctx.tenant_id,
    )


@asynccontextmanager
async def _open_built_service(ctx: JobContext, settings: Settings) -> AsyncGenerator[WebhookPushService]:
    """构造作业侧推送服务并管理资源释放。

    Args:
        ctx: 作业执行上下文（取库键 / 租户主键）。
        settings: 应用配置（解析出站 / 加密 / 指标插件）。

    Yields:
        WebhookPushService: 推送服务。
    """
    ensure_job_plugins(settings)
    registry = EngineRegistry(EngineFactory(settings))
    try:
        tenant = _tenant_from_ctx(ctx)
        yield WebhookPushService(
            tenant=tenant,
            sender=resolve_webhook_sender(settings),
            secret_cipher=resolve_secret_cipher(settings),
            session_opener=make_tenant_session_opener(registry),
            config_loader=make_config_loader(registry),
            dedup=WebhookEventDedup(),
            metrics=resolve_optional_metrics(settings),
        )
    finally:
        await registry.aclose()


def build_webhook_push_service_for_job(
    ctx: JobContext,
    settings: Settings,
) -> AbstractAsyncContextManager[WebhookPushService]:
    """默认作业推送服务工厂（测试可替换 / 包装）。

    Args:
        ctx: 作业执行上下文。
        settings: 应用配置。

    Returns:
        AbstractAsyncContextManager[WebhookPushService]: 服务异步上下文。
    """
    return _open_built_service(ctx, settings)


class WebhookRetryScanJob(BaseJobHandler):
    """网络回调到期重试扫描作业（`open.webhook.retry`）。"""

    job_type = OPEN_WEBHOOK_RETRY_JOB_TYPE
    description = "扫描到期网络回调推送记录并重试投递"

    def __init__(self, *, service_factory: ServiceFactory | None = None) -> None:
        """初始化作业处理器。

        Args:
            service_factory: 可选服务工厂（单测注入替身；缺省使用默认构造）。
        """
        self._service_factory = service_factory

    async def run(self, ctx: JobContext) -> JobResult:
        """执行一轮到期重试扫描并按摘要返回作业结果。

        Args:
            ctx: 执行上下文。

        Returns:
            JobResult: 成功带扫描摘要（单条推送失败属业务结果，不令作业失败）。
        """
        settings = get_settings()
        factory: ServiceFactory = (
            self._service_factory if self._service_factory is not None else build_webhook_push_service_for_job
        )
        tenant = _tenant_from_ctx(ctx)
        async with tenant_scope(tenant), factory(ctx, settings) as service:
            summary = await service.scan_due(limit=WEBHOOK_RETRY_BATCH_SIZE)
        output: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        output.set("scanned", summary.scanned)
        output.set("delivered", summary.delivered)
        output.set("retried", summary.retried)
        output.set("failed", summary.failed)
        output.set("aborted", summary.aborted)
        output.set("conflicts", summary.conflicts)
        output.set("skipped", summary.skipped)
        output.set("auto_disabled", summary.auto_disabled)
        output.set("backlog", summary.backlog)
        message = (
            f"网络回调重试扫描完成：扫描 {summary.scanned} / 成功 {summary.delivered} / 排重试 {summary.retried}"
            f" / 耗尽 {summary.failed} / 终止 {summary.aborted} / 停用 {summary.auto_disabled}"
            f" / 积压 {summary.backlog}"
        )
        return JobResult.success(output, message=message)
