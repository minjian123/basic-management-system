"""开放令牌运行期校验服务测试（阶段十 02_02；Kiwi 3621）。

覆盖：
- `OpenTokenValidator.validate`：验签通过返回结构化 `OpenCallerIdentity`；`scopes` 为不可变集合类；
  过期 81103 透传；验签失败 / `AuthError`（Null 占位）/ 未知异常统一 81105；
  期望租户（显式 / 当前租户上下文 / 缺失 / 不一致）81105；
  客户端令牌版本 `cv < current` → 81104、`cv == current` 放行；单令牌黑名单命中 → 81104；
  Redis 不可用（版本 / 单令牌两个分支）→ 10012 / 503 fail-closed；无缓存（撤销即时生效）；
- 依赖提供者 `get_open_token_validator` 按应用装配解析 `BaseOAuthServer`（null / 真实切换）。
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.context import reset_current_tenant_id, set_current_tenant_id
from bms_core.core.exceptions import (
    OpenTokenExpiredError,
    OpenTokenInvalidError,
    OpenTokenRevokedError,
    RedisUnavailableError,
)
from bms_core.oauth.base import BaseOAuthServer, ClientCredentials, OAuthToken
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.null import NullOAuthServer
from bms_core.oauth.open_jwt import JwtOAuthServer
from bms_core.oauth.revocation import bump_client_token_version, revoke_token_id
from bms_core.oauth.token import OPEN_TOKEN_TYPE_ACCESS, TOKEN_AUDIENCE_OPEN
from bms_open.domains.open.services import token_validator as validator_module
from bms_open.domains.open.services.token_validator import (
    OpenCallerIdentity,
    OpenTokenValidator,
    get_open_token_validator,
)
from tests_support.jwt_keys import pem_pair
from tests_support.redis import install_fake_redis_client
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3621)

_ISSUER = "bms"
_TENANT = "1001"
_CLIENT = "bms_client"


def _key() -> TokenKey:
    """构造测试用 `usr-*` 密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid="usr-test", algorithm="RS256", public_key=public_pem, private_key=private_pem)


def _server(redis: Any = None) -> JwtOAuthServer:
    """构造开放令牌真实 provider。"""
    return JwtOAuthServer(issuer=_ISSUER, keys=[_key()], active_kid="usr-test", redis=redis)


def _claims(**overrides: Any) -> Any:
    """构造可篡改的开放令牌声明（基础为合法令牌）。"""
    now = int(time.time())
    data: Any = {
        "iss": _ISSUER,
        "sub": _CLIENT,
        "aud": TOKEN_AUDIENCE_OPEN,
        "typ": OPEN_TOKEN_TYPE_ACCESS,
        "client_id": _CLIENT,
        "tenant_id": _TENANT,
        "cv": 0,
        "jti": "jti-validator",
        "iat": now,
        "exp": now + 600,
        "scope": "open:read open:write",
    }
    for key, value in overrides.items():
        data[key] = value
    return data


def _sign(data: Any) -> str:
    """用测试密钥对签发指定声明的令牌。"""
    private_pem, _ = pem_pair("RS256")
    return jose_jwt.encode({"alg": "RS256", "kid": "usr-test"}, dict(data), RSAKey.import_key(private_pem))


async def _issue(server: JwtOAuthServer, *, version: int = 0, ttl: int = 600) -> str:
    """签发一枚开放访问令牌并返回紧凑串。"""
    issued = await server.issue_token(
        ClientCredentials(
            client_id=_CLIENT,
            client_secret="secret-value",
            scopes=ConcurrentStableFrozenList(("open:read", "open:write")),
            tenant_id=_TENANT,
            token_version=version,
            ttl_seconds=ttl,
        )
    )
    return issued.access_token


class _BrokenRedis:
    """命令即抛错的假 Redis。"""

    async def get(self, *args: Any, **kwargs: Any) -> None:
        """读取即抛错。"""
        del args, kwargs
        raise OSError("redis down")


class _RaisingServer(BaseOAuthServer):
    """`verify` 抛未知异常的替身（覆盖 fail-closed 转换）。"""

    auto_register = False

    async def issue_token(self, credentials: ClientCredentials) -> OAuthToken:
        """未使用。"""
        del credentials
        return OAuthToken(access_token="unused")

    async def revoke(self, token: str) -> None:
        """未使用。"""
        del token

    def verify(self, token: str) -> Any:
        """抛未知异常。"""
        del token
        raise RuntimeError("verify exploded")


class TestValidateSuccess(ServiceUnitCase):
    """验签通过：结构化身份 / 租户比对 / 版本与单令牌检查。"""

    async def test_identity_defaults(self) -> None:
        """`OpenCallerIdentity` 缺省集合为空不可变列表、版本 0（默认工厂覆盖）。"""
        identity = OpenCallerIdentity(client_id="bms_client", tenant_id=_TENANT)

        assert list(identity.scopes) == []
        assert list(identity.audience) == []
        assert (identity.token_version, identity.token_id, identity.issued_at, identity.expires_at) == (0, "", 0, 0)
        assert identity.issuer == ""

    async def test_validate_returns_structured_identity(self) -> None:
        """验签通过 + 租户一致 + 版本一致 → 返回 `OpenCallerIdentity`（集合不可变）。"""
        with install_fake_redis_client():
            server = _server()
            token = await _issue(server)
            validator = OpenTokenValidator(oauth_server=server)

            identity = await validator.validate(token, tenant_id=_TENANT)

            assert isinstance(identity, OpenCallerIdentity)
            assert (identity.client_id, identity.tenant_id) == (_CLIENT, _TENANT)
            assert list(identity.scopes) == ["open:read", "open:write"]
            assert isinstance(identity.scopes, ConcurrentStableFrozenList)
            assert isinstance(identity.audience, ConcurrentStableFrozenList)
            assert identity.token_version == 0
            assert identity.token_id
            assert identity.issuer == _ISSUER
            assert identity.expires_at > identity.issued_at > 0

    async def test_current_tenant_context_path(self) -> None:
        """未显式传租户时取当前租户上下文主键：一致放行，不一致 81105，上下文缺失 81105。"""
        with install_fake_redis_client():
            server = _server()
            token = await _issue(server)
            validator = OpenTokenValidator(oauth_server=server)

            token_ctx = set_current_tenant_id(_TENANT)
            try:
                identity = await validator.validate(token)
                assert identity.tenant_id == _TENANT
            finally:
                reset_current_tenant_id(token_ctx)

            other_ctx = set_current_tenant_id("2002")
            try:
                with pytest.raises(OpenTokenInvalidError) as exc:
                    await validator.validate(token)
                assert (exc.value.code, exc.value.http_status) == (81105, 401)
            finally:
                reset_current_tenant_id(other_ctx)

            with pytest.raises(OpenTokenInvalidError) as exc:
                await validator.validate(token)
            assert exc.value.code == 81105

    async def test_explicit_tenant_mismatch_rejected(self) -> None:
        """显式期望租户与令牌租户不一致 → 81105。"""
        with install_fake_redis_client():
            server = _server()
            token = await _issue(server)
            validator = OpenTokenValidator(oauth_server=server)

            with pytest.raises(OpenTokenInvalidError) as exc:
                await validator.validate(token, tenant_id="2002")
            assert (exc.value.code, exc.value.http_status) == (81105, 401)


class TestValidateFailures(ServiceUnitCase):
    """错误分支：过期透传 / 无效与未知异常 81105 / 版本与单令牌撤销 81104 / Redis 10012。"""

    async def test_expired_token_passthrough(self) -> None:
        """过期令牌抛 `OpenTokenExpiredError`（81103 透传）。"""
        with install_fake_redis_client():
            validator = OpenTokenValidator(oauth_server=_server())
            expired = _sign(_claims(exp=int(time.time()) - 600))

            with pytest.raises(OpenTokenExpiredError) as exc:
                await validator.validate(expired, tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81103, 401)

    async def test_invalid_token_and_unknown_error_map_to_81105(self) -> None:
        """非法令牌 / `AuthError`（Null 占位）/ 未知异常均转 `OpenTokenInvalidError` 81105。"""
        with install_fake_redis_client():
            with pytest.raises(OpenTokenInvalidError) as exc:
                await OpenTokenValidator(oauth_server=_server()).validate("not-a-jwt", tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81105, 401)

            with pytest.raises(OpenTokenInvalidError) as exc:
                await OpenTokenValidator(oauth_server=NullOAuthServer()).validate("any", tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81105, 401)

            with pytest.raises(OpenTokenInvalidError) as exc:
                await OpenTokenValidator(oauth_server=_RaisingServer()).validate("any", tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81105, 401)

    async def test_client_version_revocation_is_immediate(self) -> None:
        """内嵌 `cv` 小于当前客户端版本 → 81104 即时失效；撤销后新签发（`cv` 对齐）仍有效。"""
        with install_fake_redis_client():
            server = _server()
            validator = OpenTokenValidator(oauth_server=server)
            old_token = await _issue(server, version=0)
            assert (await validator.validate(old_token, tenant_id=_TENANT)).token_version == 0

            current = await bump_client_token_version(tenant_id=_TENANT, client_id=_CLIENT, ttl_seconds=60)
            assert current == 1
            with pytest.raises(OpenTokenRevokedError) as exc:
                await validator.validate(old_token, tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81104, 401)

            new_token = await _issue(server, version=1)
            assert (await validator.validate(new_token, tenant_id=_TENANT)).token_version == 1

    async def test_single_token_blacklist_revocation(self) -> None:
        """单令牌黑名单命中 → 81104（版本未变也拒绝）。"""
        with install_fake_redis_client():
            server = _server()
            validator = OpenTokenValidator(oauth_server=server)
            token = await _issue(server)
            claims = server.verify(token)

            await revoke_token_id(tenant_id=_TENANT, token_id=claims.token_id, ttl_seconds=60)

            with pytest.raises(OpenTokenRevokedError) as exc:
                await validator.validate(token, tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (81104, 401)

    async def test_redis_unavailable_fail_closed(self) -> None:
        """版本读取 / 单令牌黑名单读取的 Redis 异常均抛 10012 / 503 fail-closed。"""
        with install_fake_redis_client():
            server = _server()
            token = await _issue(server)

            broken = OpenTokenValidator(oauth_server=server, redis=cast("Any", _BrokenRedis()))
            with pytest.raises(RedisUnavailableError) as exc:
                await broken.validate(token, tenant_id=_TENANT)
            assert (exc.value.code, exc.value.http_status) == (10012, 503)

        async def _ok_version(**kwargs: Any) -> int:
            """版本读取成功返回 0。"""
            del kwargs
            return 0

        async def _fail_blacklist(**kwargs: Any) -> bool:
            """单令牌黑名单读取失败。"""
            del kwargs
            raise RedisUnavailableError("down")

        validator = OpenTokenValidator(oauth_server=_server())
        self.monkeypatch.setattr(validator_module, "read_client_token_version", _ok_version)
        self.monkeypatch.setattr(validator_module, "token_id_revoked", _fail_blacklist)
        with pytest.raises(RedisUnavailableError) as exc:
            await validator.validate(token, tenant_id=_TENANT)
        assert (exc.value.code, exc.value.http_status) == (10012, 503)


class TestProvider(ServiceUnitCase):
    """依赖提供者按应用装配解析 `BaseOAuthServer`（null / 真实）。"""

    async def test_returns_validator_bound_to_configured_provider(self) -> None:
        """`get_open_token_validator` 解析 `settings.oauth_server`：真实 / null 各生效。"""
        app = self.app
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=Settings.model_validate({"oauth_server": {"provider": "jwt"}}))
            )
        )
        validator = get_open_token_validator(cast("Any", request))
        assert isinstance(validator, OpenTokenValidator)
        assert isinstance(validator._oauth_server, JwtOAuthServer)  # pyright: ignore[reportPrivateUsage]

        null_settings = Settings.model_validate({"oauth_server": {"provider": ""}})
        null_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=null_settings)))
        null_validator = get_open_token_validator(cast("Any", null_request))
        assert isinstance(null_validator._oauth_server, NullOAuthServer)  # pyright: ignore[reportPrivateUsage]
        del app
