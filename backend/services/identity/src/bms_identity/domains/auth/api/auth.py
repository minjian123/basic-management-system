"""认证与身份服务端点：网关认证内部端点 + 本地登录 / 刷新 / 登出。

- `POST /api/v1/auth/introspect`：网关 forward-auth 内部端点（见下方说明）。
- `POST /api/v1/auth/login` / `refresh` / `logout`：本地账号密码登录链路（公开路径，经网关转发）；
  access 在响应体、refresh 走 httpOnly cookie（`bms_refresh_token`）。
"""

from typing import Annotated

from fastapi import Depends, Header, Request, Response

from bms_core.api.base import AuthContext, BaseRouter, require_auth
from bms_core.api.deps import (
    get_captcha,
    get_rate_limiter,
    get_realtime_publisher,
    get_service_client,
    get_service_token_issuer,
    get_session_security,
    get_session_store,
    get_tenant,
    get_tenant_source,
    get_token_verifier,
    get_user_token_issuer,
)
from bms_core.captcha.base import BaseCaptcha
from bms_core.collaboration.domain_scope import enabled_domains
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.context import current_client_ip, get_current_trace_id
from bms_core.core.exceptions import AuthError, ConfigError, ServiceUnavailableError
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession, session_scope
from bms_core.db.tenant import TenantContext, TenantLookup
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.edge.headers import SESSION_ID_HEADER, TENANT_ID_HEADER, USER_SCOPES_HEADER, USER_SUBJECT_HEADER
from bms_core.oauth.token import TOKEN_AUDIENCE_API, BaseServiceTokenIssuer, ServiceTokenSpec
from bms_core.oauth.user_token import BaseUserTokenIssuer
from bms_core.oauth.verify import BaseTokenVerifier
from bms_core.ratelimit.base import BaseRateLimiter
from bms_core.schemas.common import ApiResponse
from bms_core.security.base import BaseSessionSecurity
from bms_core.servicecall.base import BaseServiceClient
from bms_core.session.base import BaseSessionStore
from bms_core.ws.base import BaseRealtimePublisher
from bms_identity.api.tenancy import resolve_request_tenant
from bms_identity.domains.auth.api.cookies import clear_refresh_cookie, set_refresh_cookie
from bms_identity.domains.auth.schemas.auth import (
    REFRESH_COOKIE_NAME,
    ChangePasswordRequest,
    ChangePasswordResult,
    LoginRequest,
    LoginResult,
    PlatformTenantResult,
    RefreshResult,
    UserSummary,
)
from bms_identity.domains.auth.services.audit import (
    STATUS_FAILED,
    STATUS_SUCCESS,
    LoginAuditRecorder,
    classify_login_error,
)
from bms_identity.domains.auth.services.auth import CurrentUserService, LoginService
from bms_identity.domains.auth.services.session import REASON_PASSWORD_RESET, SessionService
from bms_identity.services.platform_client import PlatformCredentialClient

router = BaseRouter(key="auth", prefix="/auth", tags=["auth"], default_responses=False)

_BEARER_PREFIX = "bearer "
_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


@router.get("/introspect")
@router.post("/introspect")
async def introspect(
    request: Request,
    verifier: Annotated[BaseTokenVerifier, Depends(get_token_verifier)],
    issuer: Annotated[BaseServiceTokenIssuer, Depends(get_service_token_issuer)],
    tenant_source: Annotated[TenantLookup, Depends(get_tenant_source)],
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    forwarded_uri: Annotated[str | None, Header(alias="X-Forwarded-Uri")] = None,
) -> Response:
    """网关认证子请求：公开路径放行；受保护路径校验用户 JWT 并换发网关服务 JWT。

    Args:
        request: 请求对象（取应用配置）。
        verifier: 统一校验器（按 `aud=api` 校验用户 JWT）。
        issuer: 服务 JWT 签发者（换发网关服务 JWT）。
        tenant_source: 租户源（由令牌租户主键解析租户编码，注入 `X-Tenant-Id` 头）。
        authorization: 客户端 `Authorization` 头（网关经 `request_headers` 转发）。
        forwarded_uri: 原始请求 URI（网关 `forward-auth` 添加的 `X-Forwarded-Uri`）。

    Returns:
        Response: 200（公开路径 / 校验通过，含身份头与网关服务 JWT）或 401 / 503。
    """
    settings = request.app.state.settings
    path = (forwarded_uri or str(request.url.path)).split("?", 1)[0]
    if _is_public(path, settings.gateway.public_paths):
        return Response(status_code=200)

    token = _bearer_token(authorization)
    if token is None:
        return Response(status_code=401, headers=_UNAUTHORIZED_HEADERS)

    try:
        verified = await verifier.verify(token, audience=TOKEN_AUDIENCE_API)
    except AuthError:
        return Response(status_code=401, headers=_UNAUTHORIZED_HEADERS)
    except ServiceUnavailableError:
        return Response(status_code=503)

    spec = ServiceTokenSpec(
        service=settings.gateway.service_identity,
        scopes=ConcurrentStableFrozenList(("gateway",)),
        domains=enabled_domains(),
        tenant_id=verified.tenant_id,
        ttl=settings.gateway.token_ttl_seconds,
    )
    try:
        issued = await issuer.issue(spec)
    except ConfigError:
        return Response(status_code=503)

    headers = {USER_SUBJECT_HEADER: verified.subject, "Authorization": f"Bearer {issued.access_token}"}
    if verified.tenant_id:
        try:
            context = await tenant_source.by_id(verified.tenant_id)
        except Exception:
            return Response(status_code=503)
        headers[TENANT_ID_HEADER] = context.code
    if verified.scopes:
        headers[USER_SCOPES_HEADER] = ",".join(verified.scopes)
    if verified.token_id:
        headers[SESSION_ID_HEADER] = verified.token_id
    return Response(status_code=200, headers=headers)


def _bearer_token(authorization: str | None) -> str | None:
    """取 Bearer 令牌（大小写不敏感）。

    Args:
        authorization: `Authorization` 头原始值。

    Returns:
        str | None: 令牌紧凑串；缺失 / 非 Bearer 为 None。
    """
    if not authorization or not authorization.lower().startswith(_BEARER_PREFIX):
        return None
    return authorization[len(_BEARER_PREFIX) :].strip() or None


def _is_public(path: str, public_paths: ConcurrentStableList[str]) -> bool:
    """判定是否公开路径（前缀匹配）。

    Args:
        path: 原始请求路径（已去查询串）。
        public_paths: 公开路径清单（外部路径形态）。

    Returns:
        bool: 命中任一公开路径前缀为 True。
    """
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in public_paths)


IssuerDep = Annotated[BaseUserTokenIssuer, Depends(get_user_token_issuer)]
SecurityDep = Annotated[BaseSessionSecurity, Depends(get_session_security)]
StoreDep = Annotated[BaseSessionStore, Depends(get_session_store)]
CaptchaDep = Annotated[BaseCaptcha, Depends(get_captcha)]
LimiterDep = Annotated[BaseRateLimiter, Depends(get_rate_limiter)]
ClientDep = Annotated[BaseServiceClient, Depends(get_service_client)]
PublisherDep = Annotated[BaseRealtimePublisher, Depends(get_realtime_publisher)]
TenantDep = Annotated[TenantContext | None, Depends(get_tenant)]
TenantSourceDep = Annotated[TenantLookup, Depends(get_tenant_source)]
AuthDep = Annotated[AuthContext, Depends(require_auth)]


def _build_service(
    *,
    request: Request,
    session: DbSession,
    issuer: BaseUserTokenIssuer,
    security: BaseSessionSecurity,
    store: BaseSessionStore,
    captcha: BaseCaptcha,
    limiter: BaseRateLimiter,
    client: BaseServiceClient,
    publisher: BaseRealtimePublisher,
) -> LoginService:
    """构造登录服务（请求级会话 + 各能力域 + 配置）。

    Args:
        request: 请求对象（取应用配置）。
        session: 认证服务租户库会话。
        issuer: 用户双 token 签发者。
        security: 会话安全原语。
        store: 会话标记存储。
        captcha: 验证码基座。
        limiter: 限流基座。
        client: 服务间调用客户端。
        publisher: 实时推送器（`session.revoked` 广播占位）。

    Returns:
        LoginService: 登录服务实例。
    """
    return LoginService(
        session=session,
        uow=DbUnitOfWork(session),
        user_token_issuer=issuer,
        session_security=security,
        session_store=store,
        captcha=captcha,
        rate_limiter=limiter,
        platform_client=PlatformCredentialClient(client),
        login_settings=request.app.state.settings.login,
        session_settings=request.app.state.settings.session,
        realtime_publisher=publisher,
    )


def _set_refresh_cookie(response: Response, request: Request, token: str, max_age: int | None) -> None:
    """下发 refresh cookie（转发至 `api.cookies`，保留调用点兼容）。

    Args:
        response: 响应对象。
        request: 请求对象（取 cookie 安全开关）。
        token: refresh token 紧凑串。
        max_age: 有效期（秒）；`None` 为会话 Cookie（浏览器会话结束即失效）。
    """
    set_refresh_cookie(response, request, token, max_age)


@router.post("/login")
async def login(
    request: Request,
    req: LoginRequest,
    response: Response,
    issuer: IssuerDep,
    security: SecurityDep,
    store: StoreDep,
    captcha: CaptchaDep,
    limiter: LimiterDep,
    client: ClientDep,
    publisher: PublisherDep,
    tenant_ctx: TenantDep,
    tenant_source: TenantSourceDep,
) -> ApiResponse[LoginResult]:
    """本地账号密码登录：验证码 / 限流 / platform 凭据校验 → 签发双 token 并建会话。

    Args:
        request: 请求对象。
        req: 登录请求。
        response: 响应对象（下发 refresh cookie）。
        issuer: 用户双 token 签发者。
        security: 会话安全原语。
        store: 会话标记存储。
        captcha: 验证码基座。
        limiter: 限流基座。
        client: 服务间调用客户端。
        tenant_ctx: 请求上下文租户。
        tenant_source: 租户源。

    Returns:
        ApiResponse: 统一响应，data 为登录结果（`LoginResult`）。

    Raises:
        NeedTenantError: 未提供租户且存在多个启用租户、无法唯一解析（20007/200；data 为空）。
    """
    tenant = await resolve_request_tenant(req.tenant, tenant_ctx, tenant_source)
    if tenant.tenant_id is None:
        raise AuthError("租户缺少主键标识")
    registry: EngineRegistry = request.app.state.engine_registry
    factory = request.app.state.session_factory
    recorder = LoginAuditRecorder(
        registry=registry,
        session_factory=factory,
        settings=request.app.state.settings,
    )
    user_id: int | None = None
    status = STATUS_FAILED
    fail_reason: str | None = None
    try:
        async with session_scope(registry, db_key=tenant.db_key, factory=factory) as session:
            service = _build_service(
                request=request,
                session=session,
                issuer=issuer,
                security=security,
                store=store,
                captcha=captcha,
                limiter=limiter,
                client=client,
                publisher=publisher,
            )
            outcome = await service.login(
                req,
                tenant_id=str(tenant.tenant_id),
                tenant_code=tenant.code,
                ip=current_client_ip.get(),
                user_agent=request.headers.get("user-agent"),
            )
        status = STATUS_SUCCESS
        user_id = outcome.result.user.id
        _set_refresh_cookie(
            response, request, outcome.refresh_token, outcome.refresh_expires_in if outcome.remember_me else None
        )
        return ApiResponse.ok(outcome.result)
    except Exception as exc:
        fail_reason = classify_login_error(exc)
        raise
    finally:
        await recorder.record(
            username=req.account,
            tenant_id=str(tenant.tenant_id),
            user_id=user_id,
            ip=current_client_ip.get(),
            user_agent=request.headers.get("user-agent"),
            status=status,
            fail_reason=fail_reason,
            trace_id=get_current_trace_id(),
        )


@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    issuer: IssuerDep,
    security: SecurityDep,
    store: StoreDep,
    captcha: CaptchaDep,
    limiter: LimiterDep,
    client: ClientDep,
    publisher: PublisherDep,
    tenant_ctx: TenantDep,
) -> ApiResponse[RefreshResult]:
    """静默刷新：校验 refresh 并轮换签发新双 token（同会话 id）。

    Args:
        request: 请求对象（读 refresh cookie）。
        response: 响应对象（重设 refresh cookie）。
        issuer: 用户双 token 签发者。
        security: 会话安全原语。
        store: 会话标记存储。
        captcha: 验证码基座（未使用，保持服务构造一致）。
        limiter: 限流基座（未使用）。
        client: 服务间调用客户端（未使用）。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 统一响应，data 为刷新结果（`RefreshResult`）。

    Raises:
        AuthError: 缺少 refresh cookie / 租户上下文（20001/401）。
    """
    token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not token:
        raise AuthError("缺少刷新令牌")
    if tenant_ctx is None or tenant_ctx.tenant_id is None:
        raise AuthError("缺少租户标识")
    registry: EngineRegistry = request.app.state.engine_registry
    factory = request.app.state.session_factory
    async with session_scope(registry, db_key=tenant_ctx.db_key, factory=factory) as session:
        service = _build_service(
            request=request,
            session=session,
            issuer=issuer,
            security=security,
            store=store,
            captcha=captcha,
            limiter=limiter,
            client=client,
            publisher=publisher,
        )
        outcome = await service.refresh(
            token,
            tenant_id=str(tenant_ctx.tenant_id),
            ip=current_client_ip.get(),
            user_agent=request.headers.get("user-agent"),
        )
    _set_refresh_cookie(
        response, request, outcome.refresh_token, outcome.refresh_expires_in if outcome.remember_me else None
    )
    return ApiResponse.ok(outcome.result)


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    issuer: IssuerDep,
    security: SecurityDep,
    store: StoreDep,
    captcha: CaptchaDep,
    limiter: LimiterDep,
    client: ClientDep,
    publisher: PublisherDep,
    tenant_ctx: TenantDep,
) -> ApiResponse[None]:
    """登出（幂等）：refresh 入黑名单 + 会话撤销 + 删标记；清 cookie。

    Args:
        request: 请求对象（读 refresh cookie）。
        response: 响应对象（清 refresh cookie）。
        issuer: 用户双 token 签发者。
        security: 会话安全原语。
        store: 会话标记存储。
        captcha: 验证码基座（未使用，保持服务构造一致）。
        limiter: 限流基座（未使用）。
        client: 服务间调用客户端（未使用）。
        tenant_ctx: 请求上下文租户。

    Returns:
        ApiResponse: 统一响应（data 为 null）。
    """
    token = request.cookies.get(REFRESH_COOKIE_NAME)
    if token and tenant_ctx is not None and tenant_ctx.tenant_id is not None:
        registry: EngineRegistry = request.app.state.engine_registry
        factory = request.app.state.session_factory
        async with session_scope(registry, db_key=tenant_ctx.db_key, factory=factory) as session:
            service = _build_service(
                request=request,
                session=session,
                issuer=issuer,
                security=security,
                store=store,
                captcha=captcha,
                limiter=limiter,
                client=client,
                publisher=publisher,
            )
            await service.logout(token, tenant_id=str(tenant_ctx.tenant_id))
    clear_refresh_cookie(response)
    return ApiResponse.ok(None)


@router.post("/change-password")
async def change_password(
    request: Request,
    req: ChangePasswordRequest,
    auth: AuthDep,
    tenant_ctx: TenantDep,
    client: ClientDep,
    security: SecurityDep,
    store: StoreDep,
    publisher: PublisherDep,
) -> ApiResponse[ChangePasswordResult]:
    """自助改密（首登强制改密 / 常规改密）：旧口令校验 → 策略校验 → 更新 → 其它会话失效。

    Args:
        request: 请求对象（取引擎注册表与会话工厂）。
        req: 改密请求（旧口令 / 新口令）。
        auth: 登录态（用户主键 / 当前会话）。
        tenant_ctx: 请求上下文租户。
        client: 服务间调用客户端（platform 凭据接口）。
        security: 会话安全原语。
        store: 会话标记存储。
        publisher: 实时推送器。

    Returns:
        ApiResponse: 统一响应（data 为改密结果）。

    Raises:
        AuthError: 缺少登录态 / 租户上下文、旧口令不正确（20001 / 401）。
        PasswordPolicyViolationError: 新口令不符合策略（30005）。
        PasswordReusedError: 新口令命中历史（30006）。
    """
    if auth.user_id is None:
        raise AuthError("缺少登录用户")
    if tenant_ctx is None or tenant_ctx.tenant_id is None:
        raise AuthError("缺少租户标识")
    tenant_id = str(tenant_ctx.tenant_id)
    platform = PlatformCredentialClient(client)
    profile = await platform.user_profile(tenant_id, auth.user_id)
    if not profile.found or profile.user is None:
        raise AuthError("账号不存在或已停用")
    verified = await platform.verify(tenant_id, profile.user.username, req.old_password)
    if not verified.valid:
        raise AuthError("旧口令不正确")
    if not await platform.update_password(tenant_id, profile.user.username, req.new_password):
        raise AuthError("口令更新失败")
    registry: EngineRegistry = request.app.state.engine_registry
    factory = request.app.state.session_factory
    async with session_scope(registry, db_key=tenant_ctx.db_key, factory=factory) as session:
        service = SessionService(
            session=session,
            uow=DbUnitOfWork(session),
            security=security,
            store=store,
            publisher=publisher,
        )
        revoked = await service.revoke_user_sessions(
            auth.user_id,
            tenant=str(tenant_ctx.tenant_id),
            reason=REASON_PASSWORD_RESET,
            keep_session_id=auth.session_id,
        )
    return ApiResponse.ok(ChangePasswordResult(changed=True, revoked_sessions=len(revoked)))


@router.get("/platform-tenant")
async def platform_tenant(request: Request) -> ApiResponse[PlatformTenantResult]:
    """取平台租户编码（免登录；登录页「平台超管登录」预填）。

    Args:
        request: 请求对象（取配置）。

    Returns:
        ApiResponse: 统一响应（data 为平台租户编码）。
    """
    settings = request.app.state.settings
    return ApiResponse.ok(PlatformTenantResult(code=settings.platform_tenant.code))


@router.get("/me", responses={401: {"model": ApiResponse, "description": "未认证"}})
async def me(auth: AuthDep, client: ClientDep) -> ApiResponse[UserSummary]:
    """当前用户概要（首屏静默续期恢复用户上下文）。

    字段与登录响应**同字段、同语义**；用户不存在 / 账号停用按登录态失效（401）返回，前端据此走
    统一 401 路径（清会话 + 跳登录）；platform 不可达按 `10007` / 503 fail-closed。

    Args:
        auth: 登录态身份契约（用户主键 / 租户主键与编码）。
        client: 服务间调用客户端（构造 platform 内部接口客户端）。

    Returns:
        ApiResponse: 统一响应，data 为用户概要（`UserSummary`）。
    """
    service = CurrentUserService(PlatformCredentialClient(client))
    return ApiResponse.ok(
        await service.current_user(user_id=auth.user_id, tenant_id=auth.tenant_id, tenant_code=auth.tenant_code)
    )
