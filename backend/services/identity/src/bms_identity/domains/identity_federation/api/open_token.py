"""认证与身份服务端点：开放接口客户端凭证换令牌（`POST /api/open/token`，02_02）。

- **路由**：`BaseRouter(key="open_token", prefix="/api/open")`，免登录（客户端凭证认证）；`/api/open`
  已由操作日志 midware 排除，不进操作日志（调用审计独立产出开放调用审计记录）；
- **请求**：`application/x-www-form-urlencoded` 表单 `grant_type=client_credentials`（必填）、
  `client_id` / `client_secret`（兼容 HTTP Basic，Basic 优先）、可选 `scope`、可选 `tenant`（查询参数优先、
  表单回落）；
- **响应**：成功 200 标准 OAuth2 顶层 JSON（`TokenGrantResponse`）+ `Cache-Control: no-store`；失败抛
  `BizError` 由全局处理器输出平台统一错误体（81xxx / HTTP 映射见详细设计）；
- **审计**：每次调用（成功 / 失败 / 拒绝）经 `OpenCallAuditRecorder` 产出一条开放调用审计记录
  （字段对齐 `sys_open_log`；不落密钥与令牌明文；记录器异常不影响响应）；
- **来源 IP**：可信边缘取 `X-Real-IP` / `X-Forwarded-For` 首值，否则连接地址（仅用于 IP 白名单与审计）。
"""

from __future__ import annotations

import ipaddress
import time
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import FormData
from starlette.responses import Response

from bms_core.api.base import BaseRouter
from bms_core.api.deps import (
    get_config_source,
    get_oauth_server,
    get_open_call_audit_recorder,
    get_password_hasher,
    get_rate_limiter,
    get_tenant,
    get_tenant_source,
)
from bms_core.audit.open_call import OpenCallAuditRecord, OpenCallAuditRecorder, sanitize_audit_error_msg
from bms_core.config.base import BaseConfigSource
from bms_core.config.open_config import OpenConfig
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import BizError, OpenTokenRequestInvalidError
from bms_core.core.logging import get_logger
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import session_scope
from bms_core.db.tenant import TenantContext, TenantLookup, TenantNotFoundError
from bms_core.oauth.base import BaseOAuthServer
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitRule
from bms_core.security.base import BasePasswordHasher
from bms_identity.domains.identity_federation.api.client_auth import form_str, resolve_client_credentials
from bms_identity.domains.identity_federation.schemas.oidc import TokenGrantResponse
from bms_identity.domains.identity_federation.services.open_token import OpenTokenService

_LOGGER = get_logger("bms")

router = BaseRouter(key="open_token", prefix="/api/open", tags=["open-token"])

_SCOPE_MAX_LENGTH = 512

TenantDep = Annotated[TenantContext | None, Depends(get_tenant)]
TenantSourceDep = Annotated[TenantLookup, Depends(get_tenant_source)]
HasherDep = Annotated[BasePasswordHasher, Depends(get_password_hasher)]
LimiterDep = Annotated[BaseRateLimiter, Depends(get_rate_limiter)]
OAuthServerDep = Annotated[BaseOAuthServer, Depends(get_oauth_server)]
ConfigSourceDep = Annotated[BaseConfigSource | None, Depends(get_config_source)]
AuditorDep = Annotated[OpenCallAuditRecorder, Depends(get_open_call_audit_recorder)]


@router.post(
    "/token",
    response_model=TokenGrantResponse,
    openapi_extra={"x-error-codes": [81101, 81102, 81106, 81107, 81109, 81111, 81112]},
)
async def issue_token(
    request: Request,
    tenant_ctx: TenantDep,
    tenant_source: TenantSourceDep,
    hasher: HasherDep,
    rate_limiter: LimiterDep,
    oauth_server: OAuthServerDep,
    config_source: ConfigSourceDep,
    auditor: AuditorDep,
) -> Response:
    """客户端凭证换访问令牌（Client Credentials）。

    Args:
        request: 请求对象（表单 / Basic 凭证 / 租户 / 来源 IP）。
        tenant_ctx: 全局租户中间件解析的租户上下文（`tenant` 参数缺省时回落）。
        tenant_source: 租户源（`tenant` 参数按租户编码解析）。
        hasher: 口令哈希实现（客户端密钥比对）。
        rate_limiter: 限流实现（按 client 维度计数）。
        oauth_server: 开放接口 OAuth 服务端实现（null 占位 / 真实 jwt 按配置切换）。
        config_source: 系统参数来源（读取 `open.*` 有效期与限流档位）。
        auditor: 开放调用审计记录器。

    Returns:
        Response: 成功为 `200` 标准 OAuth2 顶层 JSON（`Cache-Control: no-store`）；失败由全局处理器输出
        平台统一错误体。
    """
    started = time.perf_counter()
    occurred_at = datetime.now(UTC).replace(tzinfo=None)
    client_ip = resolve_open_client_ip(request)
    form = await request.form()
    raw_client_id, raw_secret = resolve_client_credentials(request, form)
    client_id = (raw_client_id or "").strip()
    client_secret = (raw_secret or "").strip()
    tenant_id_str = ""
    status = 200
    error_code = ""
    error_msg = ""
    try:
        tenant = await _resolve_tenant(
            tenant_param=_tenant_param(request, form),
            tenant_ctx=tenant_ctx,
            source=tenant_source,
        )
        tenant_id_str = str(tenant.tenant_id)
        if not client_id or not client_secret:
            raise OpenTokenRequestInvalidError("令牌请求参数非法")
        scopes = _scopes_of(form)
        config = await OpenConfig.load(config_source)
        rule = RateLimitRule(limit=config.rate_limit_max_requests, window=config.rate_limit_window_seconds)
        registry: EngineRegistry = request.app.state.engine_registry
        async with session_scope(registry, db_key=tenant.db_key, factory=request.app.state.session_factory) as session:
            service = OpenTokenService(
                session=session,
                password_hasher=hasher,
                oauth_server=oauth_server,
                rate_limiter=rate_limiter,
            )
            issued = await service.issue(
                tenant_id=tenant_id_str,
                client_id=client_id,
                client_secret=client_secret,
                grant_type=form_str(form, "grant_type") or "",
                scopes=scopes,
                client_ip=client_ip,
                ttl_seconds=config.access_token_ttl_seconds,
                rule=rule,
            )
        response: Response = JSONResponse(
            content=TokenGrantResponse(
                access_token=issued.access_token,
                token_type=issued.token_type,
                expires_in=issued.expires_in,
                scope=" ".join(issued.scopes),
            ).model_dump(mode="json"),
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    except BizError as exc:
        status = exc.http_status
        error_code = str(exc.code)
        error_msg = sanitize_audit_error_msg(exc.message)
        raise
    except Exception:
        status = 500
        error_code = ""
        error_msg = "服务异常"
        raise
    finally:
        record = OpenCallAuditRecord(
            event_id=uuid4().hex,
            method=request.method,
            status=status,
            occurred_at=occurred_at,
            tenant_id=tenant_id_str,
            client_id=client_id,
            path=request.url.path,
            ip=client_ip,
            cost_time=max(0, int((time.perf_counter() - started) * 1000)),
            error_code=error_code,
            error_msg=error_msg,
        )
        await _safe_record(auditor, record)
    return response


async def _resolve_tenant(
    *,
    tenant_param: str,
    tenant_ctx: TenantContext | None,
    source: TenantLookup,
) -> TenantContext:
    """解析令牌端点生效租户（`tenant` 参数优先，缺省回落全局租户上下文）。

    Args:
        tenant_param: 请求携带的租户编码（查询参数或表单；空串表示未提供）。
        tenant_ctx: 全局租户中间件解析的租户上下文（可为 None）。
        source: 租户源。

    Returns:
        TenantContext: 生效租户（租户主键非空）。

    Raises:
        OpenTokenRequestInvalidError: 缺租户 / 未知租户 / 租户缺主键（81112 / 400）。
    """
    if tenant_param:
        if tenant_ctx is not None and tenant_ctx.code == tenant_param:
            resolved = tenant_ctx
        else:
            try:
                resolved = await source.by_code(tenant_param)
            except TenantNotFoundError as exc:
                raise OpenTokenRequestInvalidError("令牌请求参数非法") from exc
    elif tenant_ctx is not None:
        resolved = tenant_ctx
    else:
        raise OpenTokenRequestInvalidError("令牌请求参数非法")
    if resolved.tenant_id is None:
        raise OpenTokenRequestInvalidError("令牌请求参数非法")
    return resolved


def _tenant_param(request: Request, form: FormData) -> str:
    """取请求携带的租户编码（查询参数优先、表单回落）。

    Args:
        request: 请求对象。
        form: 表单数据。

    Returns:
        str: 租户编码；未提供为空串。
    """
    query = (request.query_params.get("tenant") or "").strip()
    if query:
        return query
    raw = form.get("tenant")
    return raw.strip() if isinstance(raw, str) else ""


def _scopes_of(form: FormData) -> ConcurrentStableList[str]:
    """解析请求 `scope`（单值空格拆分去重保序；多值 / 非字符串非法）。

    Args:
        form: 表单数据。

    Returns:
        ConcurrentStableList[str]: 请求 scope 列表（未传为空列表）。

    Raises:
        OpenTokenRequestInvalidError: 多值 / 非字符串 / 超长（81112 / 400）。
    """
    values = form.getlist("scope")
    if not values:
        return ConcurrentStableList()
    if len(values) != 1 or not isinstance(values[0], str):
        raise OpenTokenRequestInvalidError("令牌请求参数非法")
    text = values[0]
    if len(text) > _SCOPE_MAX_LENGTH:
        raise OpenTokenRequestInvalidError("令牌请求参数非法")
    return ConcurrentStableList(item for item in text.split() if item)


def resolve_open_client_ip(request: Request) -> str:
    """解析令牌端点来源 IP（可信边缘取转发头，否则连接地址；解析失败返回空串）。

    Args:
        request: 请求对象。

    Returns:
        str: 合法 IP 文本；无法解析为空串（白名单非空时 fail-closed）。
    """
    if getattr(request.state, "edge_trusted", False):
        real_ip = _parse_ip(request.headers.get("x-real-ip"))
        if real_ip:
            return real_ip
        forwarded = _first_forwarded(request.headers.get("x-forwarded-for"))
        parsed = _parse_ip(forwarded)
        if parsed:
            return parsed
    client = request.client
    return _parse_ip(client.host if client is not None else None)


def _first_forwarded(raw: str | None) -> str:
    """取 `X-Forwarded-For` 首值。

    Args:
        raw: 请求头原文（可为 None）。

    Returns:
        str: 首值（去空白）；缺失为空串。
    """
    if not raw:
        return ""
    return raw.split(",", 1)[0].strip()


def _parse_ip(value: str | None) -> str:
    """校验并归一化 IP 文本。

    Args:
        value: 原始 IP 文本（可为 None）。

    Returns:
        str: 合法 IP 规范文本；缺失 / 非法为空串。
    """
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


async def _safe_record(recorder: OpenCallAuditRecorder, record: OpenCallAuditRecord) -> None:
    """产出审计记录（记录器异常吞掉并记告警，不改变令牌响应）。

    Args:
        recorder: 审计记录器。
        record: 开放调用审计记录。
    """
    try:
        await recorder.record(record)
    except Exception:
        _LOGGER.warning("open_call_audit_failed", event_id=record.event_id)
