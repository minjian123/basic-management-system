"""认证与身份服务内部端点：客户端凭证校验与配置读取（服务间能力调用，不经网关）。

- **能力**：`identity.identity_federation.client-verify`（`kind=read`，声明在 `deploy/registry/identity.toml`）；
- **鉴权**：`require_capability`——只接受有效服务 JWT（`aud=service`），调用方须有该能力有效分配且
  `domains` claim 含 `identity_federation`；用户票据与网关代发票据一律拒；
- **租户**：由服务 JWT `tenant` claim / `X-Tenant-ID` 经全局租户中间件解析租户库；
- **响应**：统一响应 `ClientVerifyResult`（始终 200 结构化结果，不含密钥明文与哈希）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from bms_core.api.base import BaseRouter
from bms_core.api.capability import require_capability
from bms_core.api.deps import get_audit_capturer, get_password_hasher, get_tenant
from bms_core.audit.base import AuditCapturer
from bms_core.core.exceptions import AuthError
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import session_scope
from bms_core.db.tenant import TenantContext
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.schemas.common import ApiResponse
from bms_core.security.base import BasePasswordHasher
from bms_identity.capabilities import CAPABILITY_IDENTITY_CLIENT_CONFIG, CAPABILITY_IDENTITY_CLIENT_VERIFY
from bms_identity.domains.identity_federation.schemas.oidc import (
    ClientConfigRequest,
    ClientConfigResult,
    ClientVerifyRequest,
    ClientVerifyResult,
)
from bms_identity.domains.identity_federation.services.clients import ClientService

router = BaseRouter(
    key="identity_internal_clients",
    prefix="/identity/internal/clients",
    tags=["identity-internal"],
    dependencies=[Depends(require_capability(CAPABILITY_IDENTITY_CLIENT_VERIFY))],
)

config_router = BaseRouter(
    key="identity_internal_client_config",
    prefix="/identity/internal/clients",
    tags=["identity-internal"],
    dependencies=[Depends(require_capability(CAPABILITY_IDENTITY_CLIENT_CONFIG))],
)

TenantDep = Annotated[TenantContext | None, Depends(get_tenant)]
HasherDep = Annotated[BasePasswordHasher, Depends(get_password_hasher)]
AuditDep = Annotated[AuditCapturer, Depends(get_audit_capturer)]


def _require_tenant(tenant: TenantContext | None) -> TenantContext:
    """取请求租户上下文（缺失抛认证错误）。

    Args:
        tenant: 请求上下文租户。

    Returns:
        TenantContext: 生效租户。

    Raises:
        AuthError: 缺少租户标识 / 租户主键（20001/401）。
    """
    if tenant is None:
        raise AuthError("缺少租户标识")
    if tenant.tenant_id is None:
        raise AuthError("租户缺少主键标识")
    return tenant


@router.post("/verify")
async def verify_client(
    request: Request,
    req: ClientVerifyRequest,
    tenant_ctx: TenantDep,
    hasher: HasherDep,
    audit: AuditDep,
) -> ApiResponse[ClientVerifyResult]:
    """校验客户端凭证与状态并返回配置（只读，不含密钥明文与哈希）。

    Args:
        request: 请求对象。
        req: 校验请求（`client_id` + `client_secret`）。
        tenant_ctx: 请求上下文租户。
        hasher: 口令哈希实现（密钥校验）。
        audit: 审计捕获器（只读路径不写业务审计，保持服务构造一致）。

    Returns:
        ApiResponse: 统一响应，data 为结构化校验结果。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = ClientService(session=session, uow=DbUnitOfWork(session), password_hasher=hasher, audit=audit)
        result = await service.verify_credentials(
            client_id=req.client_id,
            client_secret=req.client_secret,
            tenant_id=str(tenant.tenant_id),
        )
    return ApiResponse.ok(result)


@config_router.post("/config")
async def read_client_config(
    request: Request,
    req: ClientConfigRequest,
    tenant_ctx: TenantDep,
    hasher: HasherDep,
    audit: AuditDep,
) -> ApiResponse[ClientConfigResult]:
    """读取客户端当前配置（只读，不含密钥明文与哈希）。

    Args:
        request: 请求对象。
        req: 配置读取请求（`client_id`）。
        tenant_ctx: 请求上下文租户。
        hasher: 口令哈希实现（保持服务构造一致，本路径不使用）。
        audit: 审计捕获器（只读路径不写业务审计，保持服务构造一致）。

    Returns:
        ApiResponse: 统一响应，data 为结构化配置结果（未找到 `found=False`）。
    """
    tenant = _require_tenant(tenant_ctx)
    registry: EngineRegistry = request.app.state.engine_registry
    async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
        service = ClientService(session=session, uow=DbUnitOfWork(session), password_hasher=hasher, audit=audit)
        result = await service.config(client_id=req.client_id, tenant_id=str(tenant.tenant_id))
    return ApiResponse.ok(result)
