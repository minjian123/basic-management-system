"""开放接口能力域：OAuth2 服务端签发 / 撤销与 scope 校验契约（真实 authlib 随系统集成 / 认证阶段回补）。

- `GRANT_TYPES`：授权类型清单（Client Credentials / 授权码 / 刷新），占位期**仅登记不校验**。
- `TOKEN_TYPE_BEARER`：令牌类型（响应 `token_type` / `Authorization` 头）。
- `ClientCredentials` / `OAuthToken`：客户端凭证与令牌响应数据契约（frozen dataclass）。
- `BaseOAuthServer`：能力域中间层契约（`key = "oauth_server"`）——异步 `issue_token`（Client Credentials 签发）/
  `revoke`（独立撤销）。
- `BaseScopeChecker`：能力域中间层契约（`key = "scope_checker"`）——同步 `check(granted, required)`
  判定授权面 scope（与内部权限码 `BasePermissionChecker` 分工，开放接口**先 scope 后权限码**）。
- `get_oauth_server` / `get_scope_checker`：依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

口径：本域覆盖**开放接口 client 侧**（Client Credentials）、**服务身份自签**（双类 JWT 之一的服务 JWT，
见同域 `token.py` / `jwt.py` / `verify.py` / `keys.py`）与**用户双 token 自签**（`user_token.py` / `user_jwt.py`，
access / refresh `aud=api`）；外部 IdP 仅承担 SSO 授权码流程（`bms_core/idp/`，登录链路归阶段六）；
`app/scope/` 的 `DataScope` 是**数据范围注入**（行级过滤），与本域 OAuth scope（授权面收敛）语义不同，两者不混用。
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import ClassVar, cast

from fastapi import Request

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError
from bms_core.core.objects import BaseSecretMaterialContract, BaseTokenClaimsContract, BaseTokenContract
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin

__all__ = [
    "GRANT_TYPES",
    "NULL_ACCESS_TOKEN",
    "TOKEN_TYPE_BEARER",
    "BaseOAuthServer",
    "BaseScopeChecker",
    "ClientCredentials",
    "OAuthToken",
    "OpenAccessClaims",
    "get_oauth_server",
    "get_scope_checker",
]

GRANT_TYPES: ConcurrentStableList[str] = ConcurrentStableList(
    ("client_credentials", "authorization_code", "refresh_token")
)
"""授权类型清单（Client Credentials / OIDC 授权码 / 刷新）；占位期仅登记不校验。"""

TOKEN_TYPE_BEARER = "Bearer"
"""令牌类型（响应 token_type / Authorization 头）。"""

NULL_ACCESS_TOKEN = "null-access-token"
"""占位令牌取值（NullOAuthServer 固定返回，便于断言与调用链贯穿）。"""


@dataclass(frozen=True, repr=False)
class ClientCredentials(BaseSecretMaterialContract):
    """客户端凭证（Client Credentials 签发入参）。"""

    SECRET_FIELDS: ClassVar[ConcurrentStableFrozenList[str]] = ConcurrentStableFrozenList(("client_secret",))

    client_id: str
    """客户端标识（`sys_client.client_id`）。"""

    client_secret: str
    """客户端密钥。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """请求 / 生效授权范围（真实实现按 client 注册范围最小化分配）。"""

    tenant_id: str = ""
    """租户主键（雪花 id 十进制字符串；开放接口访问令牌必须非空，缺省空串保持兼容）。"""

    token_version: int = 0
    """签发时客户端令牌版本（开放接口访问令牌内嵌 `cv` claim）。"""

    ttl_seconds: int = 0
    """有效期覆盖（秒；`0` 取实现默认 TTL）。"""


@dataclass(frozen=True)
class OpenAccessClaims(BaseTokenClaimsContract):
    """开放接口访问令牌校验结果（`BaseOAuthServer.verify` 返回）。"""

    subject: str
    """主体（`sub`；等于 `client_id`）。"""

    token_type: str = ""
    """令牌类型（`typ`；真实令牌为 `open_access`）。"""

    audience: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """受众（`aud`）。"""

    issuer: str = ""
    """签发方（`iss`）。"""

    client_id: str = ""
    """客户端业务标识（扩展 claim `client_id`）。"""

    tenant_id: str = ""
    """租户主键（扩展 claim `tenant_id`）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """授权范围（claim `scope` 拆分）。"""

    token_version: int = 0
    """客户端令牌版本（扩展 claim `cv`）。"""

    token_id: str = ""
    """令牌 id（`jti`；单令牌黑名单键依据）。"""

    expires_at: int = 0
    """过期时间（`exp`，Unix 秒）。"""

    issued_at: int = 0
    """签发时间（`iat`，Unix 秒）。"""

    payload: ConcurrentStableFrozenDict[str, object] = field(default_factory=ConcurrentStableFrozenDict[str, object])
    """完整声明载荷（只读映射）。"""


@dataclass(frozen=True)
class OAuthToken(BaseTokenContract):
    """令牌响应（OAuth2 令牌语义；占位为固定值）。"""

    access_token: str
    """访问令牌。"""

    token_type: str = TOKEN_TYPE_BEARER
    """令牌类型。"""

    expires_in: int = 0
    """有效期（秒）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """生效的授权范围。"""


class BaseOAuthServer(BasePluggable, ABC):
    """开放接口服务端契约：Client Credentials 签发 + 独立撤销。"""

    key: str = "oauth_server"
    plugin_key: str = "oauth_server"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    async def issue_token(self, credentials: ClientCredentials) -> OAuthToken:
        """签发访问令牌（Client Credentials）。

        Args:
            credentials: 客户端凭证（含可选请求 scope）。

        Returns:
            OAuthToken: 令牌响应。
        """

    @abstractmethod
    async def revoke(self, token: str) -> None:
        """撤销访问令牌（独立撤销）。

        Args:
            token: 访问令牌（实现内部解析 jti / 黑名单）。
        """

    def verify(self, token: str) -> OpenAccessClaims:
        """校验开放接口访问令牌（默认 fail-closed：未选真实实现一律拒绝）。

        Args:
            token: 访问令牌（JWT 紧凑串）。

        Returns:
            OpenAccessClaims: 校验通过后的开放接口令牌声明。

        Raises:
            AuthError: 未装配真实实现（默认）或验签 / 声明校验失败（20001 / 401）。
        """
        raise AuthError("访问令牌校验失败")


class BaseScopeChecker(BasePluggable, ABC):
    """scope 校验契约：已授权范围是否覆盖接口所需范围。"""

    key: str = "scope_checker"
    plugin_key: str = "scope_checker"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    def check(self, granted: Iterable[str], required: str) -> bool:
        """判定 scope 是否覆盖。

        Args:
            granted: 已授权 scope（来自访问令牌）。
            required: 接口所需 scope。

        Returns:
            bool: 覆盖为 True。
        """


def get_oauth_server(request: Request) -> BaseOAuthServer:
    """取应用级开放接口服务端（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        BaseOAuthServer: 应用装配的服务端实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseOAuthServer",
        resolve_plugin(
            "oauth_server",
            settings.oauth_server.provider,
            expected_version=BaseOAuthServer.contract_version,
        ),
    )


def get_scope_checker(request: Request) -> BaseScopeChecker:
    """取应用级 scope 检查器（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        BaseScopeChecker: 应用装配的检查器实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseScopeChecker",
        resolve_plugin(
            "scope_checker",
            settings.scope_checker.provider,
            expected_version=BaseScopeChecker.contract_version,
        ),
    )
