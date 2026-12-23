"""开放接口服务：运行期开放访问令牌校验（验签 + 客户端令牌版本 + 单令牌黑名单）。

- 经 `BaseOAuthServer.verify` 本地 JWKS 验签（受众 `aud=open`、类型 `typ=open_access`）；
- 验签通过后比对当前租户与令牌 `tenant_id`，每次读 Redis 客户端令牌版本（`cv < current` → 81104）
  与单令牌黑名单（命中 → 81104）；Redis 不可用 fail-closed（10012 / 503）；不缓存、不查库、不记令牌明文；
- 供 03_01 开放接口调用接入层直接 `Depends(get_open_token_validator)`；`/api/open` 业务路由与 IP 前置 /
  防重放 / 配额 / 统一审计归 03_01。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Request
from redis.asyncio import Redis as AsyncRedis

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import AuthError, OpenApiError, OpenTokenInvalidError, OpenTokenRevokedError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.tenant import current_tenant_id_str
from bms_core.oauth.base import BaseOAuthServer, get_oauth_server
from bms_core.oauth.revocation import read_client_token_version, token_id_revoked, token_version_revoked

__all__ = ["OpenCallerIdentity", "OpenTokenValidator", "get_open_token_validator"]


def _empty_frozen_list() -> ConcurrentStableFrozenList[str]:
    """构造空不可变字符串列表默认值。

    Returns:
        ConcurrentStableFrozenList[str]: 空不可变列表。
    """
    return ConcurrentStableFrozenList()


@dataclass(frozen=True)
class OpenCallerIdentity(BaseValueObject):
    """开放接口调用方身份（验签与撤销校验通过后的结构化结果）。"""

    client_id: str
    """客户端业务标识（来自访问令牌）。"""

    tenant_id: str
    """租户主键（来自访问令牌，已与当前租户比对一致）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """令牌内嵌授权范围。"""

    token_version: int = 0
    """令牌内嵌客户端令牌版本（`cv`）。"""

    token_id: str = ""
    """令牌 id（`jti`）。"""

    issued_at: int = 0
    """签发时间（`iat`，Unix 秒）。"""

    expires_at: int = 0
    """过期时间（`exp`，Unix 秒）。"""

    issuer: str = ""
    """签发方（`iss`）。"""

    audience: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """受众（`aud`）。"""


class OpenTokenValidator(BaseFrameworkObject):
    """开放接口访问令牌运行期校验服务（验签 + 租户一致 + 版本 / 单令牌黑名单）。"""

    def __init__(self, *, oauth_server: BaseOAuthServer, redis: AsyncRedis | None = None) -> None:
        """初始化。

        Args:
            oauth_server: 开放接口 OAuth 服务端实现（`verify` 本地验签；null 配置下 fail-closed）。
            redis: 显式注入的异步客户端（None 取共享实例）。
        """
        self._oauth_server = oauth_server
        self._redis = redis

    async def validate(self, token: str, *, tenant_id: str | None = None) -> OpenCallerIdentity:
        """校验开放接口访问令牌与撤销状态。

        Args:
            token: 访问令牌（JWT 紧凑串）。
            tenant_id: 期望租户主键（None 取当前请求租户上下文）。

        Returns:
            OpenCallerIdentity: 校验通过的结构化调用方身份。

        Raises:
            OpenTokenInvalidError: 验签失败 / 声明非法 / 租户不一致（81105 / 401）。
            OpenTokenExpiredError: 令牌已过期（81103 / 401）。
            OpenTokenRevokedError: 令牌已被撤销（81104 / 401）。
            RedisUnavailableError: 撤销状态存储不可用（10012 / 503）。
        """
        try:
            claims = self._oauth_server.verify(token)
        except AuthError as exc:
            raise OpenTokenInvalidError("访问令牌无效") from exc
        except Exception as exc:
            if isinstance(exc, OpenApiError):
                raise
            raise OpenTokenInvalidError("访问令牌无效") from exc
        expected_tenant = tenant_id if tenant_id is not None else current_tenant_id_str()
        if not expected_tenant or claims.tenant_id != expected_tenant:
            raise OpenTokenInvalidError("访问令牌无效")
        current_version = await read_client_token_version(
            tenant_id=claims.tenant_id,
            client_id=claims.client_id,
            redis=self._redis,
        )
        if token_version_revoked(claims.token_version, current_version):
            raise OpenTokenRevokedError("访问令牌已被撤销")
        if await token_id_revoked(tenant_id=claims.tenant_id, token_id=claims.token_id, redis=self._redis):
            raise OpenTokenRevokedError("访问令牌已被撤销")
        return OpenCallerIdentity(
            client_id=claims.client_id,
            tenant_id=claims.tenant_id,
            scopes=claims.scopes,
            token_version=claims.token_version,
            token_id=claims.token_id,
            issued_at=claims.issued_at,
            expires_at=claims.expires_at,
            issuer=claims.issuer,
            audience=claims.audience,
        )


def get_open_token_validator(request: Request) -> OpenTokenValidator:
    """取开放接口令牌校验器（依赖注入提供者；供 03_01 开放接口接入层复用）。

    Args:
        request: 请求对象。

    Returns:
        OpenTokenValidator: 令牌校验器实例（按配置解析 `BaseOAuthServer`，无状态）。
    """
    return OpenTokenValidator(oauth_server=get_oauth_server(request))
