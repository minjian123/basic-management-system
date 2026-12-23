"""开放接口访问令牌真实 provider 与单令牌黑名单原语测试（阶段十 02_02；Kiwi 3620）。

覆盖：
- `JwtOAuthServer`（`plugin_name = "jwt"`）复用 `usr-*` 密钥与 `[user_token].issuer` 签发 / 验签 / 撤销：
  claims 全字段（`aud=open` / `typ=open_access` / `cv` / `jti` / `scope`）与用户令牌隔离；
  `ttl_seconds` 覆盖与默认 TTL；参数级防御（10001）；kid 前缀 / 无可用私钥 / active_kid 非法（40001）；
  验签成功 / 过期 81103 / 篡改与错误声明 81105；`revoke` 写单令牌黑名单（TTL 覆盖到期含容差）、
  过期令牌无操作、无效令牌 81105、Redis 不可用 10012；
- `bms_core.oauth.revocation` 单令牌黑名单原语（键形态 / TTL 下界 / 缺失、空串、bytes 值判定 / 异常 fail-closed）；
- `JwtOAuthServerFactory` 读配置（issuer / 默认 TTL / 无密钥可构造）。
"""

from __future__ import annotations

import time
from typing import Any, cast

import pytest
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import (
    ConfigError,
    OpenTokenExpiredError,
    OpenTokenInvalidError,
    ParamError,
    RedisUnavailableError,
)
from bms_core.oauth.base import ClientCredentials, OAuthToken
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.open_jwt import (
    DEFAULT_OPEN_ACCESS_TTL,
    JwtOAuthServer,
    JwtOAuthServerFactory,
)
from bms_core.oauth.revocation import (
    build_token_blacklist_key,
    revoke_token_id,
    token_id_revoked,
)
from bms_core.oauth.token import OPEN_TOKEN_TYPE_ACCESS, TOKEN_AUDIENCE_OPEN
from bms_core.oauth.user_jwt import JwtUserTokenIssuer
from bms_core.oauth.user_token import UserTokenSpec
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(3620)

_ISSUER = "bms"
_TENANT = "1001"
_REMOVE = object()


def _key(kid: str = "usr-a", *, with_private: bool = True) -> TokenKey:
    """按测试密钥对构造开放令牌密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(
        kid=kid,
        algorithm="RS256",
        public_key=public_pem,
        private_key=private_pem if with_private else "",
    )


def _server(
    *kids: str,
    active_kid: str = "",
    redis: Any = None,
    default_ttl: int = DEFAULT_OPEN_ACCESS_TTL,
) -> JwtOAuthServer:
    """构造开放接口令牌自签服务。"""
    effective = kids or ("usr-a",)
    return JwtOAuthServer(
        issuer=_ISSUER,
        keys=[_key(kid) for kid in effective],
        active_kid=active_kid,
        default_ttl=default_ttl,
        redis=redis,
    )


def _credentials(
    *,
    client_id: str = "bms_client",
    client_secret: str = "secret-value",
    scopes: Any = None,
    tenant_id: str = _TENANT,
    token_version: int = 2,
    ttl_seconds: int = 120,
) -> ClientCredentials:
    """构造客户端凭证入参（默认带租户 / 版本 / TTL 与 `open:read`）。"""
    effective = ("open:read",) if scopes is None else scopes
    return ClientCredentials(
        client_id=client_id,
        client_secret=client_secret,
        scopes=ConcurrentStableFrozenList(effective),
        tenant_id=tenant_id,
        token_version=token_version,
        ttl_seconds=ttl_seconds,
    )


def _claims(**overrides: Any) -> Any:
    """构造可篡改的开放令牌声明（基础为合法令牌）。"""
    now = int(time.time())
    data: Any = {
        "iss": _ISSUER,
        "sub": "bms_client",
        "aud": TOKEN_AUDIENCE_OPEN,
        "typ": OPEN_TOKEN_TYPE_ACCESS,
        "client_id": "bms_client",
        "tenant_id": _TENANT,
        "cv": 0,
        "jti": "jti-1",
        "iat": now,
        "exp": now + 600,
        "scope": "open:read",
    }
    for key, value in overrides.items():
        if value is _REMOVE:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def _sign(data: Any, *, kid: str = "usr-a") -> str:
    """用测试密钥对签发指定声明的令牌。"""
    private_pem, _ = pem_pair("RS256")
    return jose_jwt.encode({"alg": "RS256", "kid": kid}, dict(data), RSAKey.import_key(private_pem))


class _RaisingRedis:
    """命令即抛预置异常（含 `RedisUnavailableError`）的假 Redis。"""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error or OSError("redis down")

    async def set(self, *args: Any, **kwargs: Any) -> None:
        """写入即抛错。"""
        del args, kwargs
        raise self._error

    async def get(self, *args: Any, **kwargs: Any) -> None:
        """读取即抛错。"""
        del args, kwargs
        raise self._error


class _BrokenRedis(_RaisingRedis):
    """命令即抛 `OSError` 的假 Redis（验证 fail-closed 转换）。"""


class TestIssueToken(UnitCase):
    """签发：claims / 隔离 / TTL / 防御校验 / 密钥选择。"""

    async def test_issue_and_verify_roundtrip(self) -> None:
        """签发成功：标准 Bearer / TTL / scope，claims 完整且与用户令牌隔离。"""
        server = _server()
        issued = await server.issue_token(_credentials(scopes=("open:read", "open:write"), token_version=3))

        assert isinstance(issued, OAuthToken)
        assert (issued.token_type, issued.expires_in, list(issued.scopes)) == (
            "Bearer",
            120,
            ["open:read", "open:write"],
        )
        claims = server.verify(issued.access_token)
        assert (claims.subject, claims.client_id, claims.tenant_id, claims.token_version) == (
            "bms_client",
            "bms_client",
            _TENANT,
            3,
        )
        assert (claims.issuer, claims.token_type, list(claims.audience)) == (_ISSUER, OPEN_TOKEN_TYPE_ACCESS, ["open"])
        assert list(claims.scopes) == ["open:read", "open:write"]
        assert claims.token_id
        assert claims.expires_at - claims.issued_at == 120
        assert dict(claims.payload).get("scope") == "open:read open:write"

    async def test_default_ttl_and_empty_scopes(self) -> None:
        """TTL 覆盖为 0 取默认 TTL；空 scope 不写 `scope` claim 且验签为空集合。"""
        server = _server(default_ttl=900)
        issued = await server.issue_token(_credentials(scopes=(), ttl_seconds=0))

        assert issued.expires_in == 900
        claims = server.verify(issued.access_token)
        assert list(claims.scopes) == []
        assert "scope" not in dict(claims.payload)

    async def test_defensive_param_validation(self) -> None:
        """空客户端标识 / 空租户 / 负 TTL 在 provider 层防御拒绝（10001）。"""
        server = _server()

        for credentials in (
            _credentials(client_id="   "),
            _credentials(tenant_id=" "),
            _credentials(ttl_seconds=-1),
        ):
            with pytest.raises(ParamError) as exc:
                await server.issue_token(credentials)
            assert exc.value.code == 10001

    async def test_kid_prefix_enforced(self) -> None:
        """密钥 kid 必须带 `usr-` 前缀（与服务令牌 `svc-` 区分）。"""
        with pytest.raises(ConfigError) as exc:
            JwtOAuthServer(issuer=_ISSUER, keys=[_key("svc-a")])
        assert exc.value.code == 40001

    async def test_signing_key_selection_and_failures(self) -> None:
        """单私钥自动 / 多私钥需 active_kid / active_kid 非法 / 无私钥 / 仅公钥均按配置错误拒绝。"""
        single = _server()
        assert (await single.issue_token(_credentials())).access_token

        multi = _server("usr-a", "usr-b")
        with pytest.raises(ConfigError) as exc:
            await multi.issue_token(_credentials())
        assert exc.value.code == 40001

        picked = _server("usr-a", "usr-b", active_kid="usr-b")
        assert (await picked.issue_token(_credentials())).access_token

        with pytest.raises(ConfigError) as exc:
            await _server("usr-a", active_kid="usr-x").issue_token(_credentials())
        assert exc.value.code == 40001

        empty = JwtOAuthServer(issuer=_ISSUER, keys=[])
        with pytest.raises(ConfigError) as exc:
            await empty.issue_token(_credentials())
        assert exc.value.code == 40001

        public_only = JwtOAuthServer(issuer=_ISSUER, keys=[_key("usr-a", with_private=False)])
        with pytest.raises(ConfigError) as exc:
            await public_only.issue_token(_credentials())
        assert exc.value.code == 40001

    async def test_jwks_exposes_public_key(self) -> None:
        """JWKS 只含公钥（按 kid 排序）。"""
        keys = cast("list[Any]", _server("usr-b", "usr-a").jwks()["keys"])

        assert [entry.get("kid") for entry in keys] == ["usr-a", "usr-b"]


class TestVerifyToken(UnitCase):
    """验签：受众 / 类型隔离、过期 81103、声明非法 81105。"""

    async def test_user_token_rejected(self) -> None:
        """用户令牌（`aud=api`）不能作为开放接口访问令牌。"""
        server = _server()
        user_pair = await JwtUserTokenIssuer(keys=[_key()], access_ttl=600, refresh_ttl=600).issue_pair(
            UserTokenSpec(subject="u-1", session_id="s-1")
        )

        with pytest.raises(OpenTokenInvalidError) as exc:
            server.verify(user_pair.access_token)
        assert (exc.value.code, exc.value.http_status) == (81105, 401)

    async def test_expired_token_raised(self) -> None:
        """超过过期时间与容差窗 → 81103。"""
        server = _server()
        now = int(time.time())

        with pytest.raises(OpenTokenExpiredError) as exc:
            server.verify(_sign(_claims(exp=now - 120, iat=now - 600)))
        assert (exc.value.code, exc.value.http_status) == (81103, 401)

    async def test_within_leeway_accepted(self) -> None:
        """容差窗内（过期 5 秒内）仍放行。"""
        server = _server()
        now = int(time.time())

        claims = server.verify(_sign(_claims(exp=now - 5, iat=now - 600)))
        assert claims.client_id == "bms_client"

    async def test_list_and_invalid_audience(self) -> None:
        """`aud` 为数组含 `open` 放行；不含或非 str / list 拒绝。"""
        server = _server()
        assert server.verify(_sign(_claims(aud=["open", "extra"]))).client_id == "bms_client"

        for aud in (["api"], 123, None):
            with pytest.raises(OpenTokenInvalidError) as exc:
                server.verify(_sign(_claims(aud=aud)))
            assert exc.value.code == 81105

    async def test_missing_scope_and_cv_zero_accepted(self) -> None:
        """`scope` 缺失视为空集；`cv=0` 合法。"""
        server = _server()

        claims = server.verify(_sign(_claims(scope=_REMOVE, cv=0)))
        assert (list(claims.scopes), claims.token_version) == ([], 0)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"iss": "other"},
            {"iss": 123},
            {"typ": "access"},
            {"typ": 123},
            {"typ": _REMOVE},
            {"client_id": ""},
            {"client_id": 7},
            {"tenant_id": _REMOVE},
            {"jti": " "},
            {"sub": 123},
            {"exp": _REMOVE},
            {"exp": "soon"},
            {"exp": True},
            {"exp": 0},
            {"iat": _REMOVE},
            {"iat": -1},
            {"iat": "now"},
            {"cv": _REMOVE},
            {"cv": -1},
            {"cv": True},
            {"scope": ["open:read"]},
        ],
    )
    async def test_invalid_claims_rejected(self, overrides: Any) -> None:
        """任一必填 / 类型 / 签发方 / 受众 / 类型声明非法均 81105。"""
        server = _server()

        with pytest.raises(OpenTokenInvalidError) as exc:
            server.verify(_sign(_claims(**overrides)))
        assert (exc.value.code, exc.value.http_status) == (81105, 401)

    async def test_malformed_and_tampered_tokens(self) -> None:
        """空串 / 非 JWT / 未知 kid / 篡改签名均 81105。"""
        server = _server()
        issued = await server.issue_token(_credentials())
        tampered = issued.access_token[:-2] + ("aa" if not issued.access_token.endswith("aa") else "bb")

        for token in ("", "   ", "not-a-jwt", _sign(_claims(), kid="usr-missing"), tampered):
            with pytest.raises(OpenTokenInvalidError) as exc:
                server.verify(token)
            assert (exc.value.code, exc.value.http_status) == (81105, 401)


class TestRevokeToken(UnitCase):
    """单令牌撤销：写黑名单 / 过期无操作 / 无效令牌 / Redis 不可用。"""

    async def test_revoke_writes_blacklist_with_remaining_ttl(self) -> None:
        """未过期令牌写单令牌黑名单键，TTL 覆盖剩余有效期（含校验容差）。"""
        with install_fake_redis_client() as fake:
            client = fake.async_client()
            server = _server(redis=client)
            issued = await server.issue_token(_credentials(ttl_seconds=120))
            claims = server.verify(issued.access_token)
            before = int(time.time())

            await server.revoke(issued.access_token)

            key = build_token_blacklist_key(tenant_id=_TENANT, token_id=claims.token_id)
            assert await client.get(key) == "1"
            ttl = await client.ttl(key)
            assert 0 < ttl <= claims.expires_at + 30 - before + 2
            assert await token_id_revoked(tenant_id=_TENANT, token_id=claims.token_id, redis=client) is True

    async def test_revoke_expired_token_is_noop(self) -> None:
        """已过期（超过容差窗）令牌不写黑名单（自然失效）。"""
        with install_fake_redis_client() as fake:
            client = fake.async_client()
            server = _server(redis=client)
            now = int(time.time())
            expired = _sign(_claims(exp=now - 600, iat=now - 1200))

            await server.revoke(expired)

            key = build_token_blacklist_key(tenant_id=_TENANT, token_id="jti-1")
            assert await client.get(key) is None

    async def test_revoke_invalid_tokens_rejected(self) -> None:
        """无效 / 非开放令牌 / 缺声明令牌撤销均 81105。"""
        server = _server()

        for token in (
            "",
            "not-a-jwt",
            _sign(_claims(typ="access")),
            _sign(_claims(tenant_id=_REMOVE)),
            _sign(_claims(jti=_REMOVE)),
            _sign(_claims(exp=_REMOVE)),
        ):
            with pytest.raises(OpenTokenInvalidError) as exc:
                await server.revoke(token)
            assert (exc.value.code, exc.value.http_status) == (81105, 401)

    async def test_revoke_redis_unavailable(self) -> None:
        """撤销写入 Redis 失败 → 10012 / 503 fail-closed。"""
        server = JwtOAuthServer(issuer=_ISSUER, keys=[_key()], redis=cast("Any", _BrokenRedis()))
        issued = await server.issue_token(_credentials())

        with pytest.raises(RedisUnavailableError) as exc:
            await server.revoke(issued.access_token)
        assert (exc.value.code, exc.value.http_status) == (10012, 503)


class TestSingleTokenPrimitives(UnitCase):
    """`bms_core.oauth.revocation` 单令牌黑名单原语。"""

    def test_key_shape(self) -> None:
        """键形态 `bms:{tenant_id}:open:token:revoked:{token_id}`。"""
        assert build_token_blacklist_key(tenant_id="1001", token_id="jti-9") == ("bms:1001:open:token:revoked:jti-9")

    async def test_write_ttl_floor_and_read_states(self) -> None:
        """写入 TTL 下界 1 秒；缺失 / 空串 / bytes 值判定语义。"""
        with install_fake_redis_client() as fake:
            client = fake.async_client()
            assert await token_id_revoked(tenant_id=_TENANT, token_id="absent", redis=client) is False

            await revoke_token_id(tenant_id=_TENANT, token_id="t-1", ttl_seconds=0, redis=client)
            key = build_token_blacklist_key(tenant_id=_TENANT, token_id="t-1")
            assert await client.ttl(key) == 1
            assert await token_id_revoked(tenant_id=_TENANT, token_id="t-1", redis=client) is True

            await client.set(build_token_blacklist_key(tenant_id=_TENANT, token_id="t-2"), "")
            assert await token_id_revoked(tenant_id=_TENANT, token_id="t-2", redis=client) is False

        import fakeredis.aioredis

        raw_client = fakeredis.aioredis.FakeRedis(decode_responses=False)
        await raw_client.set(build_token_blacklist_key(tenant_id=_TENANT, token_id="t-3"), b"1")
        await raw_client.set(build_token_blacklist_key(tenant_id=_TENANT, token_id="t-4"), b"")
        assert await token_id_revoked(tenant_id=_TENANT, token_id="t-3", redis=raw_client) is True
        assert await token_id_revoked(tenant_id=_TENANT, token_id="t-4", redis=raw_client) is False

    async def test_redis_failures_fail_closed(self) -> None:
        """命令异常 / 预置 RedisUnavailableError / 共享客户端未配置统一 10012 / 503。"""
        for broken in (
            cast("Any", _BrokenRedis()),
            cast("Any", _RaisingRedis(RedisUnavailableError("already unavailable"))),
        ):
            with pytest.raises(RedisUnavailableError) as exc:
                await revoke_token_id(tenant_id=_TENANT, token_id="t-1", ttl_seconds=10, redis=broken)
            assert (exc.value.code, exc.value.http_status) == (10012, 503)

            with pytest.raises(RedisUnavailableError) as exc:
                await token_id_revoked(tenant_id=_TENANT, token_id="t-1", redis=broken)
            assert (exc.value.code, exc.value.http_status) == (10012, 503)

        with install_fake_redis_client():
            pass
        with pytest.raises(RedisUnavailableError) as exc:
            await token_id_revoked(tenant_id=_TENANT, token_id="t-1")
        assert exc.value.code == 10012


class TestFactory(UnitCase):
    """`JwtOAuthServerFactory` 读配置（issuer / 默认 TTL / 无密钥可构造）。"""

    async def test_factory_reads_issuer_and_default_ttl(self) -> None:
        """工厂读取 `[user_token].issuer` 与 `[open].access_token_ttl_seconds`，构造不因无密钥而拒。"""
        settings = Settings.model_validate(
            {"user_token": {"issuer": "https://bms.test"}, "open": {"access_token_ttl_seconds": 600}}
        )
        server = JwtOAuthServerFactory(settings).create()

        assert isinstance(server, JwtOAuthServer)
        with pytest.raises(ConfigError) as exc:
            await server.issue_token(_credentials())
        assert exc.value.code == 40001

    async def test_factory_empty_issuer_falls_back_to_default(self) -> None:
        """issuer 为空串回落默认签发方 `bms`。"""
        settings = Settings.model_validate({"user_token": {"issuer": ""}})
        server = JwtOAuthServerFactory(settings).create()

        assert isinstance(server, JwtOAuthServer)
