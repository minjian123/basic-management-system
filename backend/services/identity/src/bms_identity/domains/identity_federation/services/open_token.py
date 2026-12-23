"""认证与身份服务 services 层：开放接口客户端凭证换令牌编排（`POST /api/open/token`）。

- 编排完整业务校验（不查密文日志）：`grant_type` → 按 client 限流 → 查租户库 `sys_client` →
  凭证（存在 / 机密客户端 / 密钥哈希）→ 状态 → 授权类型 → IP 白名单 → 请求 scope ⊆ 已授予 →
  读取当前客户端令牌版本 → `BaseOAuthServer.issue_token` 签发；
- 签名 / 验签内核由 `JwtOAuthServer`（`bms_core.oauth.open_jwt`）承担，服务层不接触私钥；
- 全部校验失败抛出既有 `OpenApiError` 子段异常（81101 / 81102 / 81106 / 81107 / 81109 / 81111），
  Redis 不可用由 `bms_core.oauth.revocation` 抛 `RedisUnavailableError`（10012 / 503）。
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field
from typing import ClassVar, cast

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    OpenClientCredentialInvalidError,
    OpenClientDisabledError,
    OpenGrantTypeUnsupportedError,
    OpenIpNotAllowedError,
    OpenRateLimitedError,
    OpenScopeNotGrantedError,
)
from bms_core.core.objects import BaseFrameworkObject, BaseSecretMaterialContract
from bms_core.db.session import DbSession
from bms_core.oauth.base import TOKEN_TYPE_BEARER, BaseOAuthServer, ClientCredentials
from bms_core.oauth.revocation import read_client_token_version
from bms_core.oauth.scopes import known_scopes
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitRule, build_rate_limit_key
from bms_core.security.base import BasePasswordHasher
from bms_identity.domains.identity_federation.repositories.client import SysClientRepository

__all__ = ["GRANT_CLIENT_CREDENTIALS", "OpenTokenIssued", "OpenTokenService"]

GRANT_CLIENT_CREDENTIALS = "client_credentials"
"""Client Credentials 授权类型（本端点唯一接受值）。"""


def _empty_frozen_list() -> ConcurrentStableFrozenList[str]:
    """构造空不可变字符串列表默认值。

    Returns:
        ConcurrentStableFrozenList[str]: 空不可变列表。
    """
    return ConcurrentStableFrozenList()


@dataclass(frozen=True, repr=False)
class OpenTokenIssued(BaseSecretMaterialContract):
    """换令牌结果（`access_token` 在 repr 中遮蔽，禁止落日志）。"""

    SECRET_FIELDS: ClassVar[ConcurrentStableFrozenList[str]] = ConcurrentStableFrozenList(("access_token",))

    access_token: str
    """访问令牌（JWT 紧凑串）。"""

    token_type: str = TOKEN_TYPE_BEARER
    """令牌类型（响应 `token_type`）。"""

    expires_in: int = 0
    """有效期（秒）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """生效授权范围。"""


class OpenTokenService(BaseFrameworkObject):
    """开放接口客户端凭证换令牌编排服务（每请求装配：会话 / 哈希器 / OAuth 服务端 / 限流器）。"""

    def __init__(
        self,
        *,
        session: DbSession,
        password_hasher: BasePasswordHasher,
        oauth_server: BaseOAuthServer,
        rate_limiter: BaseRateLimiter,
    ) -> None:
        """初始化。

        Args:
            session: identity 服务租户库会话。
            password_hasher: 口令 / 客户端密钥哈希实现（密钥校验）。
            oauth_server: 开放接口 OAuth 服务端实现（配置切换 null / 真实）。
            rate_limiter: 限流实现（按 client 维度计数）。
        """
        self._repo = SysClientRepository(session)
        self._hasher = password_hasher
        self._oauth_server = oauth_server
        self._rate_limiter = rate_limiter

    async def issue(
        self,
        *,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        grant_type: str,
        scopes: ConcurrentStableList[str],
        client_ip: str,
        ttl_seconds: int,
        rule: RateLimitRule,
    ) -> OpenTokenIssued:
        """校验并按 Client Credentials 签发访问令牌。

        Args:
            tenant_id: 租户主键（雪花 id 十进制字符串；令牌版本键与限流键租户位）。
            client_id: 客户端业务标识。
            client_secret: 客户端密钥。
            grant_type: 授权类型（仅接受 `client_credentials`）。
            scopes: 请求 scope（空 = 授予已授予全部；非空须 ⊆ 已授予且已登记）。
            client_ip: 来源 IP（IP 白名单校验；白名单非空且无法解析时拒绝）。
            ttl_seconds: 访问令牌有效期（秒；来自 `OpenConfig.access_token_ttl_seconds`）。
            rule: 换令牌限流规则（来自 `OpenConfig`）。

        Returns:
            OpenTokenIssued: 换令牌结果（access_token / token_type / expires_in / scopes）。

        Raises:
            OpenGrantTypeUnsupportedError: 授权类型不支持（81111 / 400）。
            OpenRateLimitedError: 限流命中（81109 / 429）。
            OpenClientCredentialInvalidError: 凭证无效 / 公共客户端 / 不存在（81101 / 401）。
            OpenClientDisabledError: 应用已停用（81102 / 403）。
            OpenIpNotAllowedError: 来源 IP 不在白名单（81107 / 403）。
            OpenScopeNotGrantedError: 未授予所需授权范围（81106 / 403）。
            RedisUnavailableError: 令牌版本读取失败（10012 / 503）。
        """
        if grant_type != GRANT_CLIENT_CREDENTIALS:
            raise OpenGrantTypeUnsupportedError("不支持的授权类型")
        key = build_rate_limit_key(dimension="client", target=f"{client_id}:token", tenant=tenant_id)
        decision = await self._rate_limiter.check(key, rule)
        if not decision.allowed:
            raise OpenRateLimitedError("开放接口令牌请求过于频繁")
        row = await self._repo.get_by_client_id(client_id)
        if row is None or not row.client_secret_hash:
            raise OpenClientCredentialInvalidError("客户端凭证无效")
        secret = client_secret.strip()
        if not secret or not self._hasher.verify(secret, row.client_secret_hash):
            raise OpenClientCredentialInvalidError("客户端凭证无效")
        if row.status != "enabled":
            raise OpenClientDisabledError("应用已停用")
        grant_types = _parse_list(row.grant_types)
        if GRANT_CLIENT_CREDENTIALS not in grant_types:
            raise OpenGrantTypeUnsupportedError("不支持的授权类型")
        if not _ip_allowed(client_ip, _parse_list(row.ip_whitelist)):
            raise OpenIpNotAllowedError("来源 IP 不在允许白名单内")
        allowed_scopes = _parse_list(row.scopes)
        requested = _normalize_scopes(scopes)
        if requested:
            known = known_scopes()
            if any(item not in allowed_scopes or item not in known for item in requested):
                raise OpenScopeNotGrantedError("未授予所需授权范围")
            effective = ConcurrentStableFrozenList(requested)
        else:
            effective = ConcurrentStableFrozenList(allowed_scopes)
        current_version = await read_client_token_version(tenant_id=tenant_id, client_id=row.client_id)
        token = await self._oauth_server.issue_token(
            ClientCredentials(
                client_id=row.client_id,
                client_secret=secret,
                scopes=effective,
                tenant_id=tenant_id,
                token_version=current_version,
                ttl_seconds=ttl_seconds,
            )
        )
        return OpenTokenIssued(
            access_token=token.access_token,
            token_type=token.token_type,
            expires_in=token.expires_in,
            scopes=token.scopes,
        )


def _ip_allowed(client_ip: str, entries: ConcurrentStableList[str]) -> bool:
    """判定来源 IP 是否命中白名单（空白名单不限制）。

    Args:
        client_ip: 来源 IP（可能为空串 / 非 IP 文本）。
        entries: 归一化后的 IP / CIDR 白名单条目（IPv4 / IPv6）。

    Returns:
        bool: 空白名单为 True；否则来源 IP 合法且命中任一条目为 True。
    """
    if not entries:
        return True
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if address.version == network.version and address in network:
            return True
    return False


def _parse_list(raw: str | None) -> ConcurrentStableList[str]:
    """解析 JSON 数组列（与客户端管理展示口径一致；非法返回空列表）。

    Args:
        raw: 列原文。

    Returns:
        ConcurrentStableList[str]: 字符串列表。
    """
    try:
        parsed = json.loads(raw or "[]")
    except ValueError:
        return ConcurrentStableList()
    if not isinstance(parsed, list):
        return ConcurrentStableList()
    return ConcurrentStableList(str(item) for item in cast("list[object]", parsed))


def _normalize_scopes(values: ConcurrentStableList[str]) -> ConcurrentStableList[str]:
    """归一化请求 scope（去空白、去重、保持插入序）。

    Args:
        values: 请求 scope 列表。

    Returns:
        ConcurrentStableList[str]: 归一化结果。
    """
    seen: ConcurrentStableList[str] = ConcurrentStableList()
    for value in values:
        item = (value or "").strip()
        if item and item not in seen:
            seen.add(item)
    return seen
