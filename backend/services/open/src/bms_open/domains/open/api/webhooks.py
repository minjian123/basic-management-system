"""网络回调订阅管理面端点（`/api/v1/webhooks`，阶段十 04_01）。

- 鉴权：`require_auth` + 权限码（列表 / 推送记录查询 `open:view`；创建 / 更新 / 删除 / 重置密钥 /
  手动重试 `open:manage`）；
- 数据源：`open` 服务租户库 `sys_webhook` / `sys_webhook_log`；响应仅创建与重置返回一次性明文密钥；
- 七类操作：列表（状态 / 事件筛选）、创建、更新（PUT 全量四项）、删除（软删）、重置密钥、
  推送记录查询（状态 / 事件筛选）、手动重试（仅 `failed` 且订阅启用；重置为待重试）。
"""

from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import Depends, Path, Query, Request

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.deps import get_secret_cipher, get_tenant
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import session_scope
from bms_core.db.tenant import TenantContext
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.domains.open.repositories.webhook import parse_events
from bms_open.domains.open.schemas.webhook import (
    WebhookCreated,
    WebhookCreateRequest,
    WebhookDeleted,
    WebhookItem,
    WebhookLogItem,
    WebhookSecretReset,
    WebhookUpdateRequest,
)
from bms_open.domains.open.services.webhook_service import WebhookService

__all__ = ["router"]

router = BaseRouter(
    key="open_webhooks",
    prefix="/webhooks",
    tags=["webhooks"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_VIEW = require_permission("open:view")
_REQUIRE_MANAGE = require_permission("open:manage")

TenantDep = Annotated[TenantContext | None, Depends(get_tenant)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]
WebhookIdPath = Annotated[int, Path(description="网络回调订阅主键")]
LogIdPath = Annotated[int, Path(description="推送记录主键")]
StatusFilterQuery = Annotated[Literal["enabled", "disabled"] | None, Query(description="订阅状态筛选")]
LogStatusFilterQuery = Annotated[Literal["pending", "success", "failed"] | None, Query(description="推送状态筛选")]
EventFilterQuery = Annotated[str | None, Query(description="事件名筛选（精确）", max_length=128)]


def _require_tenant(tenant: TenantContext | None) -> TenantContext:
    """取生效租户（缺失即认证失败）。

    Args:
        tenant: 请求上下文租户。

    Returns:
        TenantContext: 生效租户。

    Raises:
        AuthError: 缺少租户标识（20001 / 401）。
    """
    if tenant is None:
        raise AuthError("缺少租户标识")
    return tenant


def _allow_private_hosts(request: Request) -> bool:
    """取部署级私网回调地址放行开关。

    Args:
        request: 请求对象。

    Returns:
        bool: 是否放行私网 / 回环回调地址。
    """
    return cast("Settings", request.app.state.settings).open.webhook_allow_private_hosts


def _item(row: SysWebhook) -> WebhookItem:
    """订阅行 → 列表 / 更新响应项（不含密钥）。

    Args:
        row: 订阅行。

    Returns:
        WebhookItem: 响应项。
    """
    return WebhookItem(
        id=row.id,
        name=row.name,
        url=row.url,
        events=parse_events(row.events),
        status=row.status,
        fail_count=row.fail_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _created(row: SysWebhook, secret: str) -> WebhookCreated:
    """创建响应（完整订阅项 + 一次性明文密钥）。

    Args:
        row: 新建订阅行。
        secret: 本次生成的密钥明文。

    Returns:
        WebhookCreated: 创建响应。
    """
    return WebhookCreated(
        id=row.id,
        name=row.name,
        url=row.url,
        events=parse_events(row.events),
        status=row.status,
        fail_count=row.fail_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
        secret=secret,
    )


def _log_item(row: SysWebhookLog) -> WebhookLogItem:
    """推送记录行 → 响应项（载荷原样 JSON 文本）。

    Args:
        row: 推送记录行。

    Returns:
        WebhookLogItem: 响应项。
    """
    return WebhookLogItem(
        id=row.id,
        webhook_id=row.webhook_id,
        event_id=row.event_id,
        event=row.event,
        payload=row.payload,
        url=row.url,
        status=row.status,
        retry_count=row.retry_count,
        next_retry_at=row.next_retry_at,
        error_msg=row.error_msg,
        occurred_at=row.occurred_at,
        created_at=row.created_at,
    )


def _page(items: ConcurrentStableList[WebhookItem], total: int, query: BasePageQuery) -> BasePageResponse[WebhookItem]:
    """构造订阅分页响应。

    Args:
        items: 当前页订阅项。
        total: 总数。
        query: 分页请求。

    Returns:
        BasePageResponse[WebhookItem]: 分页响应。
    """
    return BasePageResponse[WebhookItem](list=items, total=total, page=query.page, size=query.size)


def _log_page(
    items: ConcurrentStableList[WebhookLogItem], total: int, query: BasePageQuery
) -> BasePageResponse[WebhookLogItem]:
    """构造推送记录分页响应。

    Args:
        items: 当前页推送记录项。
        total: 总数。
        query: 分页请求。

    Returns:
        BasePageResponse[WebhookLogItem]: 分页响应。
    """
    return BasePageResponse[WebhookLogItem](list=items, total=total, page=query.page, size=query.size)


@router.get(
    "",
    dependencies=[Depends(_REQUIRE_VIEW)],
    openapi_extra={"x-error-codes": [10001]},
)
async def list_webhooks(
    request: Request,
    tenant_ctx: TenantDep,
    page: PageDep,
    status: StatusFilterQuery = None,
    event: EventFilterQuery = None,
) -> ApiResponse[BasePageResponse[WebhookItem]]:
    """网络回调订阅分页列表（状态 / 事件筛选）。

    Args:
        request: 请求对象（取租户库会话资源）。
        tenant_ctx: 请求上下文租户。
        page: 分页 / 排序参数。
        status: 状态筛选（enabled / disabled）。
        event: 事件名精确筛选。

    Returns:
        ApiResponse: 分页订阅项（不含密钥）。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        rows, total = await service.list(page, status=status, event=event)
        items = ConcurrentStableList(_item(row) for row in rows)
    return ApiResponse.ok(_page(items, total, page))


@router.post(
    "",
    dependencies=[Depends(_REQUIRE_MANAGE)],
    openapi_extra={"x-error-codes": [10001, 82103, 82104]},
)
async def create_webhook(
    request: Request,
    req: WebhookCreateRequest,
    tenant_ctx: TenantDep,
) -> ApiResponse[WebhookCreated]:
    """创建网络回调订阅（返回一次性明文密钥）。

    Args:
        request: 请求对象（取租户库会话资源）。
        req: 创建请求。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 订阅项 + 一次性明文密钥。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        row, secret = await service.create(name=req.name, url=req.url, events=req.events)
        created = _created(row, secret)
    return ApiResponse.ok(created)


@router.put(
    "/{webhook_id}",
    dependencies=[Depends(_REQUIRE_MANAGE)],
    openapi_extra={"x-error-codes": [10001, 82101, 82103, 82104]},
)
async def update_webhook(
    request: Request,
    req: WebhookUpdateRequest,
    webhook_id: WebhookIdPath,
    tenant_ctx: TenantDep,
) -> ApiResponse[WebhookItem]:
    """全量更新订阅（名称 / 回调地址 / 事件集合 / 状态）。

    Args:
        request: 请求对象（取租户库会话资源）。
        req: 更新请求（四项必填）。
        webhook_id: 订阅主键。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 更新后的订阅项（不含密钥）。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        row = await service.update(
            webhook_id,
            name=req.name,
            url=req.url,
            events=req.events,
            status=req.status,
        )
        item = _item(row)
    return ApiResponse.ok(item)


@router.delete(
    "/{webhook_id}",
    dependencies=[Depends(_REQUIRE_MANAGE)],
    openapi_extra={"x-error-codes": [82101]},
)
async def delete_webhook(
    request: Request,
    webhook_id: WebhookIdPath,
    tenant_ctx: TenantDep,
) -> ApiResponse[WebhookDeleted]:
    """软删除订阅（不连带日志；删除后子端点统一按订阅不存在拒绝）。

    Args:
        request: 请求对象（取租户库会话资源）。
        webhook_id: 订阅主键。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 删除结果（主键 + deleted=true）。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        deleted_id = await service.delete(webhook_id)
    return ApiResponse.ok(WebhookDeleted(id=deleted_id, deleted=True))


@router.post(
    "/{webhook_id}/reset-secret",
    dependencies=[Depends(_REQUIRE_MANAGE)],
    openapi_extra={"x-error-codes": [82101, 82105]},
)
async def reset_webhook_secret(
    request: Request,
    webhook_id: WebhookIdPath,
    tenant_ctx: TenantDep,
) -> ApiResponse[WebhookSecretReset]:
    """重置订阅签名密钥（旧密钥即时失效，新明文仅本次返回）。

    Args:
        request: 请求对象（取租户库会话资源）。
        webhook_id: 订阅主键。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 订阅主键与新密钥明文。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        reset_id, secret = await service.reset_secret(webhook_id)
    return ApiResponse.ok(WebhookSecretReset(id=reset_id, secret=secret))


@router.get(
    "/{webhook_id}/logs",
    dependencies=[Depends(_REQUIRE_VIEW)],
    openapi_extra={"x-error-codes": [10001, 82101]},
)
async def list_webhook_logs(
    request: Request,
    webhook_id: WebhookIdPath,
    tenant_ctx: TenantDep,
    page: PageDep,
    status: LogStatusFilterQuery = None,
    event: EventFilterQuery = None,
) -> ApiResponse[BasePageResponse[WebhookLogItem]]:
    """推送记录分页查询（状态 / 事件筛选）。

    Args:
        request: 请求对象（取租户库会话资源）。
        webhook_id: 订阅主键。
        tenant_ctx: 请求上下文租户。
        page: 分页 / 排序参数。
        status: 推送状态筛选（pending / success / failed）。
        event: 事件名精确筛选。

    Returns:
        ApiResponse: 分页推送记录项（载荷为 JSON 文本原值）。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        rows, total = await service.list_logs(webhook_id, page, status=status, event=event)
        items = ConcurrentStableList(_log_item(row) for row in rows)
    return ApiResponse.ok(_log_page(items, total, page))


@router.post(
    "/{webhook_id}/logs/{log_id}/retry",
    dependencies=[Depends(_REQUIRE_MANAGE)],
    openapi_extra={"x-error-codes": [82101, 82102, 82106, 82107]},
)
async def retry_webhook_log(
    request: Request,
    webhook_id: WebhookIdPath,
    log_id: LogIdPath,
    tenant_ctx: TenantDep,
) -> ApiResponse[WebhookLogItem]:
    """手动重试失败推送（重置为待重试，由 04_02 重试调度实际重推）。

    Args:
        request: 请求对象（取租户库会话资源）。
        webhook_id: 订阅主键。
        log_id: 推送记录主键。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 更新后的推送记录项。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = WebhookService(
            session=session,
            uow=DbUnitOfWork(session),
            secret_cipher=get_secret_cipher(request),
            allow_private_hosts=_allow_private_hosts(request),
        )
        row = await service.retry_log(webhook_id, log_id)
        item = _log_item(row)
    return ApiResponse.ok(item)
