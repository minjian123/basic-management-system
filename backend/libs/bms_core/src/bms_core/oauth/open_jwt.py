"""oauth 能力域真实实现：开放接口访问令牌（Client Credentials）签发 / 验签 / 单令牌撤销。

- `JwtOAuthServer`（`plugin_name = "jwt"`）：复用 `[security].keys`（`usr-*` kid）与 `[user_token].issuer`，
  按 `aud=open` / `typ=open_access` 签发短时访问令牌（claims：`sub` / `client_id` / `tenant_id` / `scope` /
  `cv` / `jti` / `iat` / `exp`）；本地 JWKS 验签；`revoke` 写单令牌黑名单键（TTL = 剩余有效期含校验容差）；
- `JwtOAuthServerFactory`：显式工厂（读 `[user_token].issuer` / `[security]` 密钥 / `[open]` 默认 TTL；
  构造不因无密钥而拒，签发时无可用私钥才报 `ConfigError`）。

口径：密钥、签发方与公钥发布（identity `/.well-known/jwks.json`）与用户令牌同源，靠专用受众 `aud=open`
与类型 `typ=open_access` 与用户令牌（`aud=api`）、服务令牌（`aud=service`）及 OIDC 令牌四向隔离。
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from typing import cast
from uuid import uuid4

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import ECKey, RSAKey
from redis.asyncio import Redis as AsyncRedis

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, OpenTokenExpiredError, OpenTokenInvalidError, ParamError
from bms_core.core.factory import BasePluginFactory
from bms_core.idp.jwks import DEFAULT_ALGORITHMS, DEFAULT_LEEWAY
from bms_core.oauth.base import TOKEN_TYPE_BEARER, BaseOAuthServer, ClientCredentials, OAuthToken, OpenAccessClaims
from bms_core.oauth.keys import TokenKey, build_jwks, to_key_set
from bms_core.oauth.revocation import revoke_token_id
from bms_core.oauth.token import OPEN_TOKEN_TYPE_ACCESS, TOKEN_AUDIENCE_OPEN
from bms_core.oauth.user_token import DEFAULT_USER_TOKEN_ISSUER, USER_TOKEN_KID_PREFIX

__all__ = [
    "DEFAULT_OPEN_ACCESS_TTL",
    "JwtOAuthServer",
    "JwtOAuthServerFactory",
]

DEFAULT_OPEN_ACCESS_TTL = 3600
"""开放接口访问令牌默认有效期（秒；与 `[open].access_token_ttl_seconds` 缺省一致）。"""


class JwtOAuthServer(BaseOAuthServer):
    """开放接口访问令牌自签实现：joserfc 签名 + 本地 JWKS 验签 + 单令牌黑名单撤销。"""

    plugin_name: str = "jwt"

    def __init__(
        self,
        *,
        issuer: str = DEFAULT_USER_TOKEN_ISSUER,
        keys: Iterable[TokenKey],
        active_kid: str = "",
        default_ttl: int = DEFAULT_OPEN_ACCESS_TTL,
        algorithms: ConcurrentStableList[str] | None = None,
        leeway: int = DEFAULT_LEEWAY,
        redis: AsyncRedis | None = None,
    ) -> None:
        """初始化。

        Args:
            issuer: 自签签发方（开放令牌 `iss`；与用户令牌同源）。
            keys: 密钥集（kid 必须带 `usr-` 前缀）。
            active_kid: 当前签名密钥 kid（多把签名私钥时必填）。
            default_ttl: 默认有效期（秒；`ClientCredentials.ttl_seconds` 为 0 时采用）。
            algorithms: 允许算法白名单；None 取默认（仅 RS256 / ES256）。
            leeway: 时间声明容差（秒；过期判定与撤销黑名单 TTL 对齐）。
            redis: 显式注入的异步客户端（None 取共享实例；单令牌黑名单写入用）。

        Raises:
            ConfigError: 密钥 kid 缺 `usr-` 前缀 / 密钥材料非法（40001）。
        """
        self._issuer = issuer
        self._default_ttl = default_ttl
        self._active_kid = active_kid
        self._algorithms = tuple(DEFAULT_ALGORITHMS if algorithms is None else algorithms)
        self._leeway = leeway
        self._redis = redis
        self._keys = tuple(keys)
        for key in self._keys:
            if not key.kid.startswith(USER_TOKEN_KID_PREFIX):
                raise ConfigError(f"开放接口令牌密钥 kid 必须带 {USER_TOKEN_KID_PREFIX} 前缀：{key.kid}")
        self._signing: ConcurrentStableDict[str, RSAKey | ECKey] = ConcurrentStableDict(
            {key.kid: key.signing_key() for key in self._keys if key.can_sign}
        )
        self._signing_algorithms: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {key.kid: key.algorithm for key in self._keys if key.can_sign}
        )
        self._key_set = to_key_set(self._keys)
        self._jwks = build_jwks(self._keys)

    async def issue_token(self, credentials: ClientCredentials) -> OAuthToken:
        """签发开放接口访问令牌（Client Credentials；参数级防御校验）。

        Args:
            credentials: 客户端凭证（服务层已完成业务校验后传入的生效 scope / 租户 / 版本 / TTL）。

        Returns:
            OAuthToken: 令牌响应（`expires_in` 与 `exp - iat` 一致）。

        Raises:
            ParamError: 客户端标识 / 租户为空或有效期覆盖为负（10001）。
            ConfigError: 未配置签名私钥 / active_kid 非法（40001）。
        """
        client_id = credentials.client_id.strip()
        tenant_id = credentials.tenant_id.strip()
        if not client_id or not tenant_id:
            raise ParamError("开放接口令牌签发缺少客户端标识或租户")
        if credentials.ttl_seconds < 0:
            raise ParamError("开放接口令牌有效期非法")
        ttl = credentials.ttl_seconds or self._default_ttl
        kid, key = self._signing_key()
        now = int(time.time())
        claims: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "iss": self._issuer,
                "sub": client_id,
                "aud": TOKEN_AUDIENCE_OPEN,
                "typ": OPEN_TOKEN_TYPE_ACCESS,
                "client_id": client_id,
                "tenant_id": tenant_id,
                "cv": credentials.token_version,
                "jti": uuid4().hex,
                "iat": now,
                "exp": now + ttl,
            }
        )
        if credentials.scopes:
            claims.set("scope", " ".join(credentials.scopes))
        token = jwt.encode({"alg": self._signing_algorithms[kid], "kid": kid}, dict(claims), key)
        return OAuthToken(access_token=token, token_type=TOKEN_TYPE_BEARER, expires_in=ttl, scopes=credentials.scopes)

    def verify(self, token: str) -> OpenAccessClaims:
        """本地验签开放接口访问令牌（签名 / `exp` / `iss` / `aud=open` / `typ` / 必填 claims）。

        Args:
            token: JWT 紧凑串。

        Returns:
            OpenAccessClaims: 校验通过后的开放接口令牌声明。

        Raises:
            OpenTokenInvalidError: 签名 / 声明 / 类型 / 受众非法（81105 / 401）。
            OpenTokenExpiredError: 令牌已过期（81103 / 401）。
        """
        payload = self._decode(token)
        expires_at = _require_positive_int(payload.get("exp"))
        if int(time.time()) > expires_at + self._leeway:
            raise OpenTokenExpiredError("访问令牌已过期")
        self._check_common_claims(payload)
        return OpenAccessClaims(
            subject=_require_non_empty(payload.get("sub")),
            token_type=OPEN_TOKEN_TYPE_ACCESS,
            audience=_audience_claim(payload.get("aud")),
            issuer=self._issuer,
            client_id=_require_non_empty(payload.get("client_id")),
            tenant_id=_require_non_empty(payload.get("tenant_id")),
            scopes=_scopes_claim(payload.get("scope")),
            token_version=_require_non_negative_int(payload.get("cv")),
            token_id=_require_non_empty(payload.get("jti")),
            expires_at=expires_at,
            issued_at=_require_non_negative_int(payload.get("iat")),
            payload=ConcurrentStableFrozenDict(payload),
        )

    async def revoke(self, token: str) -> None:
        """单令牌撤销（写单令牌黑名单；过期令牌自然失效不写）。

        Args:
            token: JWT 紧凑串。

        Raises:
            OpenTokenInvalidError: 令牌无效 / 声明非法（81105 / 401）。
            RedisUnavailableError: Redis 未配置 / 写入异常（10012 / 503）。
        """
        payload = self._decode(token)
        self._check_common_claims(payload)
        tenant_id = _require_non_empty(payload.get("tenant_id"))
        token_id = _require_non_empty(payload.get("jti"))
        expires_at = _require_positive_int(payload.get("exp"))
        remaining = expires_at + self._leeway - int(time.time())
        if remaining <= 0:
            return
        await revoke_token_id(
            tenant_id=tenant_id,
            token_id=token_id,
            ttl_seconds=remaining,
            redis=self._redis,
        )

    def jwks(self) -> ConcurrentStableDict[str, object]:
        """取公开 JWKS 文档（与用户令牌同源公钥）。

        Returns:
            ConcurrentStableDict[str, object]: `{"keys": [公钥 JWK, ...]}`。
        """
        return self._jwks

    def _decode(self, token: str) -> ConcurrentStableDict[str, object]:
        """验签并取原始声明载荷（不校验声明时间）。

        Args:
            token: JWT 紧凑串。

        Returns:
            ConcurrentStableDict[str, object]: 验签后的声明载荷。

        Raises:
            OpenTokenInvalidError: 验签失败 / 结构非法（81105 / 401）。
        """
        if not token.strip():
            raise OpenTokenInvalidError("访问令牌无效")
        try:
            decoded = jwt.decode(token, self._key_set, algorithms=list(self._algorithms))
        except (JoseError, ValueError, TypeError) as exc:
            raise OpenTokenInvalidError("访问令牌无效") from exc
        return ConcurrentStableDict(cast("Mapping[str, object]", decoded.claims))

    def _check_common_claims(self, payload: ConcurrentStableDict[str, object]) -> None:
        """校验签发方 / 受众 / 类型（验签与撤销共用）。

        Args:
            payload: 声明载荷。

        Raises:
            OpenTokenInvalidError: 任一不符（81105 / 401）。
        """
        issuer = payload.get("iss")
        if not isinstance(issuer, str) or issuer != self._issuer:
            raise OpenTokenInvalidError("访问令牌无效")
        if TOKEN_AUDIENCE_OPEN not in _audience_claim(payload.get("aud")):
            raise OpenTokenInvalidError("访问令牌无效")
        typ = payload.get("typ")
        if not isinstance(typ, str) or typ != OPEN_TOKEN_TYPE_ACCESS:
            raise OpenTokenInvalidError("访问令牌无效")

    def _signing_key(self) -> tuple[str, RSAKey | ECKey]:
        """解析当前签名密钥（active_kid 优先，单私钥自动）。

        Returns:
            tuple[str, RSAKey | ECKey]: (kid, 私钥对象)。

        Raises:
            ConfigError: 未配置私钥 / active_kid 非法 / 多密钥未指定（40001）。
        """
        if self._active_kid:
            key = self._signing.get(self._active_kid)
            if key is None:
                raise ConfigError(f"开放接口令牌 active_kid 未配置私钥：{self._active_kid}")
            return self._active_kid, key
        if len(self._signing) == 1:
            return next(iter(self._signing.items()))
        if not self._signing:
            raise ConfigError("开放接口令牌未配置签名私钥（经 BMS_SECURITY__KEYS 注入）")
        raise ConfigError(f"开放接口令牌存在多把签名私钥，须显式配置 active_kid：{sorted(self._signing)}")


class JwtOAuthServerFactory(BasePluginFactory[JwtOAuthServer]):
    """开放接口令牌自签工厂（读 `[user_token].issuer`、`[security]` 密钥与 `[open]` 默认 TTL）。"""

    plugin_key: str = "oauth_server"
    plugin_name: str = "jwt"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        self._settings = settings

    def create(self, options: None = None) -> JwtOAuthServer:
        """构造开放接口令牌自签实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            JwtOAuthServer: 自签实例。
        """
        security = self._settings.security
        keys = [
            TokenKey(
                kid=kid,
                algorithm=entry.algorithm,
                public_key=entry.public_key,
                private_key=entry.private_key,
            )
            for kid, entry in security.keys.items()
        ]
        return JwtOAuthServer(
            issuer=self._settings.user_token.issuer or DEFAULT_USER_TOKEN_ISSUER,
            keys=keys,
            active_kid=security.active_kid,
            default_ttl=self._settings.open.access_token_ttl_seconds,
        )


def _audience_claim(value: object) -> ConcurrentStableFrozenList[str]:
    """归一化 `aud` 声明（字符串或字符串数组）。

    Args:
        value: `aud` 声明原始值。

    Returns:
        ConcurrentStableFrozenList[str]: 受众集合。
    """
    if isinstance(value, str):
        return ConcurrentStableFrozenList((value,))
    if isinstance(value, list):
        return ConcurrentStableFrozenList(str(item) for item in cast("list[object]", value))
    return ConcurrentStableFrozenList()


def _scopes_claim(value: object) -> ConcurrentStableFrozenList[str]:
    """解析 `scope` 声明（缺失为空集合；非字符串非法）。

    Args:
        value: `scope` 声明原始值。

    Returns:
        ConcurrentStableFrozenList[str]: 授权范围集合。

    Raises:
        OpenTokenInvalidError: 声明类型非法（81105 / 401）。
    """
    if value is None:
        return ConcurrentStableFrozenList()
    if not isinstance(value, str):
        raise OpenTokenInvalidError("访问令牌无效")
    return ConcurrentStableFrozenList(item for item in value.split() if item)


def _require_non_empty(value: object) -> str:
    """取非空字符串声明。

    Args:
        value: 声明原始值。

    Returns:
        str: 去空白后的字符串。

    Raises:
        OpenTokenInvalidError: 缺失 / 非字符串 / 空串（81105 / 401）。
    """
    if not isinstance(value, str) or not value.strip():
        raise OpenTokenInvalidError("访问令牌无效")
    return value.strip()


def _require_positive_int(value: object) -> int:
    """取正整数字符串 / 数值声明。

    Args:
        value: 声明原始值。

    Returns:
        int: 正整数。

    Raises:
        OpenTokenInvalidError: 缺失 / 布尔 / 非数值 / 非正数（81105 / 401）。
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise OpenTokenInvalidError("访问令牌无效")
    number = int(value)
    if number <= 0:
        raise OpenTokenInvalidError("访问令牌无效")
    return number


def _require_non_negative_int(value: object) -> int:
    """取非负整数声明（`cv` / `iat`）。

    Args:
        value: 声明原始值。

    Returns:
        int: 非负整数。

    Raises:
        OpenTokenInvalidError: 缺失 / 布尔 / 非整数 / 负数（81105 / 401）。
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise OpenTokenInvalidError("访问令牌无效")
    number = int(value)
    if number < 0:
        raise OpenTokenInvalidError("访问令牌无效")
    return number
