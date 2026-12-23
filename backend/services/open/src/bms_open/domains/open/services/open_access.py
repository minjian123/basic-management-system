"""开放接口服务：调用接入层安全防线编排（验签 → 客户端配置 → IP → 防重放 → scope → 限流 → 配额）。

- 防线顺序固定（本地验签无外部 I/O 在前，后续拒绝无业务副作用）；
- 依赖提供者 `get_open_access_guard` 从应用装配取各能力域提供者，无状态、按请求组装；
- `OpenCallContext` 为防线通过后的不可变调用上下文（业务处理器经 `get_open_call_context` 取用）；
- 不记录令牌 / 密钥明文。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import Request

from bms_core.api.deps import (
    get_config_source,
    get_distributed_lock,
    get_metrics,
    get_rate_limiter,
    get_scope_checker,
    get_service_client,
)
from bms_core.config.base import BaseConfigSource
from bms_core.config.open_config import OpenConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.context import current_tenant
from bms_core.core.exceptions import (
    AuthError,
    OpenClientCredentialInvalidError,
    OpenClientDisabledError,
    OpenIpNotAllowedError,
    OpenRateLimitedError,
    OpenScopeNotGrantedError,
    OpenTokenInvalidError,
)
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.tenant import current_tenant_id_str
from bms_core.oauth.base import BaseScopeChecker
from bms_core.oauth.ip_whitelist import ip_allowed, resolve_open_client_ip
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitRule, build_rate_limit_key
from bms_core.tenant_module.quota import TenantQuotaClient
from bms_open.domains.open.services.open_identity_config import OpenClientConfigClient
from bms_open.domains.open.services.open_quota import OpenQuotaGuard
from bms_open.domains.open.services.open_replay import OpenReplayGuard
from bms_open.domains.open.services.token_validator import OpenTokenValidator, get_open_token_validator

if TYPE_CHECKING:
    from bms_open.domains.open.services.open_registry import OpenEndpointSpec

__all__ = [
    "OpenAccessGuard",
    "OpenCallContext",
    "get_open_access_guard",
    "get_open_call_context",
]

_BEARER_PREFIX = "bearer"
_REQUEST_STATE_KEY = "open_call"


def _empty_frozen_list() -> ConcurrentStableFrozenList[str]:
    """构造空不可变字符串列表默认值。

    Returns:
        ConcurrentStableFrozenList[str]: 空不可变列表。
    """
    return ConcurrentStableFrozenList()


@dataclass(frozen=True)
class OpenCallContext(BaseValueObject):
    """开放接口调用上下文（防线全部通过后的不可变结果）。"""

    client_id: str
    """调用方客户端业务标识。"""

    tenant_id: str
    """租户主键（令牌与当前租户一致）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """令牌内嵌授权范围。"""

    ip: str = ""
    """解析后的来源 IP（可为空串）。"""

    token_id: str = ""
    """令牌 id（`jti`）。"""

    token_version: int = 0
    """令牌内嵌客户端令牌版本（`cv`）。"""

    method: str = ""
    """HTTP 方法。"""

    path: str = ""
    """请求路径（不含查询串）。"""


def get_open_call_context(request: Request) -> OpenCallContext:
    """取开放接口调用上下文（业务处理器依赖提供者）。

    Args:
        request: 请求对象。

    Returns:
        OpenCallContext: 防线通过后的调用上下文。

    Raises:
        AuthError: 上下文缺失（20001 / 401，防御性，正常不可达）。
    """
    context = getattr(request.state, _REQUEST_STATE_KEY, None)
    if not isinstance(context, OpenCallContext):
        raise AuthError("缺少开放接口调用上下文")
    return context


class OpenAccessGuard(BaseFrameworkObject):
    """开放接口调用防线编排器（固定顺序校验，任一拒绝即抛对应业务异常）。"""

    def __init__(
        self,
        *,
        token_validator: OpenTokenValidator,
        config_client: OpenClientConfigClient,
        replay_guard: OpenReplayGuard,
        scope_checker: BaseScopeChecker,
        rate_limiter: BaseRateLimiter,
        quota_guard: OpenQuotaGuard,
        config_source: BaseConfigSource | None,
    ) -> None:
        """初始化。

        Args:
            token_validator: 开放令牌校验器（验签 / 过期 / 租户 / 版本 / 黑名单）。
            config_client: 身份客户端配置能力客户端（实时读取，不缓存）。
            replay_guard: 入站防重放守卫（时间窗 + nonce 去重）。
            scope_checker: scope 校验器（`OAuthScopeChecker`）。
            rate_limiter: 按客户端维度限流器（`BaseRateLimiter`）。
            quota_guard: 租户开放接口调用量配额守卫。
            config_source: 系统参数来源（读取 `[open]` 生效值；可为 None）。
        """
        self._token_validator = token_validator
        self._config_client = config_client
        self._replay_guard = replay_guard
        self._scope_checker = scope_checker
        self._rate_limiter = rate_limiter
        self._quota_guard = quota_guard
        self._config_source = config_source

    async def authenticate(
        self,
        request: Request,
        spec: OpenEndpointSpec,
        trace: ConcurrentStableDict[str, str],
    ) -> OpenCallContext:
        """执行完整安全防线并返回调用上下文。

        Args:
            request: 请求对象。
            spec: 命中路由的端点登记项（含所需 scope）。
            trace: 审计收集字段（`tenant_id` / `client_id` / `ip`，随校验进度回填）。

        Returns:
            OpenCallContext: 防线全部通过后的调用上下文。

        Raises:
            OpenTokenInvalidError: Bearer 缺失 / 非 Bearer / 令牌无效 / 租户不一致（81105 / 401）。
            OpenTokenExpiredError: 令牌过期（81103 / 401）。
            OpenTokenRevokedError: 令牌已撤销（81104 / 401）。
            OpenClientCredentialInvalidError: 客户端未找到或与令牌不符（81101 / 401）。
            OpenClientDisabledError: 应用已停用（81102 / 403）。
            OpenIpNotAllowedError: 来源 IP 不在白名单（81107 / 403）。
            OpenReplayRejectedError: 时间窗超窗 / nonce 非法或重复（81108 / 409）。
            OpenScopeNotGrantedError: 未授予所需 scope（81106 / 403）。
            OpenRateLimitedError: 按客户端限流命中（81109 / 429）。
            OpenQuotaExceededError: 租户调用量配额用尽（81110 / 429）。
            ServiceUnavailableError: 身份配置 / 配额下游不可用（10007 / 503）。
            RedisUnavailableError: 撤销 / 防重放 / 配额状态存储不可用（10012 / 503）。
        """
        token = _extract_bearer_token(request)
        caller = await self._token_validator.validate(token)
        trace.set("client_id", caller.client_id)
        trace.set("tenant_id", caller.tenant_id)
        config = await self._config_client.fetch(client_id=caller.client_id)
        if not config.found or config.client_id != caller.client_id or config.tenant_id != caller.tenant_id:
            raise OpenClientCredentialInvalidError("客户端凭证无效")
        if config.status != "enabled":
            raise OpenClientDisabledError("应用已停用")
        client_ip = resolve_open_client_ip(request)
        trace.set("ip", client_ip)
        if not ip_allowed(client_ip, config.ip_whitelist):
            raise OpenIpNotAllowedError("来源 IP 不在允许白名单内")
        await self._replay_guard.verify(
            tenant_id=caller.tenant_id,
            client_id=caller.client_id,
            timestamp=request.headers.get("x-timestamp"),
            nonce=request.headers.get("x-nonce"),
        )
        if not self._scope_checker.check(caller.scopes, spec.required_scope):
            raise OpenScopeNotGrantedError("未授予所需授权范围")
        open_config = await OpenConfig.load(self._config_source)
        rate_key = build_rate_limit_key(dimension="client", target=caller.client_id, tenant=caller.tenant_id)
        rule = RateLimitRule(
            limit=open_config.rate_limit_max_requests,
            window=open_config.rate_limit_window_seconds,
        )
        decision = await self._rate_limiter.check(rate_key, rule)
        if not decision.allowed:
            raise OpenRateLimitedError("开放接口调用过于频繁")
        await self._quota_guard.acquire(
            tenant_id=caller.tenant_id,
            threshold_percent=open_config.quota_alert_threshold_percent,
        )
        return OpenCallContext(
            client_id=caller.client_id,
            tenant_id=caller.tenant_id,
            scopes=caller.scopes,
            ip=client_ip,
            token_id=caller.token_id,
            token_version=caller.token_version,
            method=request.method,
            path=request.url.path,
        )


def get_open_access_guard(request: Request) -> OpenAccessGuard:
    """取开放接口调用防线编排器（依赖注入提供者；按请求组装，无状态）。

    Args:
        request: 请求对象。

    Returns:
        OpenAccessGuard: 绑定应用装配协作者的防线编排器。
    """
    service_client = get_service_client(request)
    quota_client = TenantQuotaClient(
        service_client,
        tenant_id=current_tenant_id_str(),
        tenant_code=current_tenant.get(),
    )
    return OpenAccessGuard(
        token_validator=get_open_token_validator(request),
        config_client=OpenClientConfigClient(client=service_client),
        replay_guard=OpenReplayGuard(),
        scope_checker=get_scope_checker(request),
        rate_limiter=get_rate_limiter(request),
        quota_guard=OpenQuotaGuard(
            quota=quota_client,
            lock=get_distributed_lock(request),
            metrics=get_metrics(request),
        ),
        config_source=get_config_source(request),
    )


def _extract_bearer_token(request: Request) -> str:
    """从 `Authorization` 头解析 Bearer 访问令牌。

    Args:
        request: 请求对象。

    Returns:
        str: 访问令牌紧凑串。

    Raises:
        OpenTokenInvalidError: 头缺失 / 非 Bearer / 令牌为空（81105 / 401）。
    """
    raw = request.headers.get("authorization") or ""
    parts = raw.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != _BEARER_PREFIX:
        raise OpenTokenInvalidError("访问令牌无效")
    return parts[1].strip()
