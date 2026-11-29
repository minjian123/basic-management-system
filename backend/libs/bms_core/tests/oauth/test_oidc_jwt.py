"""OIDC Provider 自签（Kiwi 2803）：ID Token / IdP access token 签发与验签 / 密钥前缀 / 工厂。

为什么钉住：BMS 兼作 IdP 时签出去的两类令牌受众不同（客户端标识与 userinfo），串用就等于让 RP 拿
ID Token 去调 userinfo（或反之）；类型强校验是这条隔离的机器判据；签发方按租户派生、校验时要求一致，
写错会让跨租户的 access token 通过本地校验。密钥沿用用户令牌密钥（usr- 前缀）。
"""

# pyright: reportUnnecessaryCast=false

from __future__ import annotations

import base64
import json
import time
from typing import Any, cast

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError, ParamError
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.oidc_jwt import JwtOidcProvider, JwtOidcProviderFactory
from bms_core.oauth.oidc_provider import OIDC_ACCESS_AUDIENCE, OIDC_TOKEN_TYPE_ACCESS, AccessTokenSpec, IdTokenSpec
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2803)

_ISSUER = "https://bms.example.com/api/v1/oidc"
_ACCESS_TTL = 300
_ID_TOKEN_TTL = 300


def _key(kid: str = "usr-a", *, with_private: bool = True) -> TokenKey:
    """按测试密钥对构造 Provider 密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid=kid, algorithm="RS256", public_key=public_pem, private_key=private_pem if with_private else "")


def _provider(*kids: str, active_kid: str = "") -> JwtOidcProvider:
    """构造 Provider（未指定 kid 时用 usr-a）。"""
    effective = kids or ("usr-a",)
    return JwtOidcProvider(
        keys=[_key(kid) for kid in effective],
        active_kid=active_kid,
        id_token_ttl=_ID_TOKEN_TTL,
        access_ttl=_ACCESS_TTL,
    )


def _claims(token: str) -> ConcurrentStableDict[str, object]:
    """解出令牌载荷（只读声明，不验签；验签由被测对象的验签入口负责）。"""
    part = token.split(".")[1]
    padding = "=" * (-len(part) % 4)
    return ConcurrentStableDict(cast("Any", json.loads(base64.urlsafe_b64decode(part + padding))))


class TestIdToken(UnitCase):
    """ID Token：受众为客户端标识、类型、可选声明、TTL。"""

    async def test_emits_id_token_claims(self) -> None:
        """固定声明（签发方 / 主体 / 受众 / 类型 / 时间）与可选声明全部写入。"""
        token = await _provider().issue_id_token(
            IdTokenSpec(
                subject="user-1",
                client_id="third-party",
                issuer=_ISSUER,
                nonce="n-1",
                auth_time=1700000000,
                preferred_username="zhangsan",
                name="张三",
            )
        )
        claims = _claims(token)

        assert (claims.get("iss"), claims.get("sub"), claims.get("aud"), claims.get("typ")) == (
            _ISSUER,
            "user-1",
            "third-party",
            "id_token",
        )
        assert (claims.get("nonce"), claims.get("auth_time")) == ("n-1", 1700000000)
        assert (claims.get("preferred_username"), claims.get("name")) == ("zhangsan", "张三")
        assert cast("Any", claims.get("exp")) - cast("Any", claims.get("iat")) == _ID_TOKEN_TTL

    async def test_optional_claims_omitted_when_empty(self) -> None:
        """可选声明为空时不写入（RP 侧按缺失处理，而不是拿到空串）。"""
        claims = _claims(await _provider().issue_id_token(IdTokenSpec(subject="u", client_id="c", issuer=_ISSUER)))

        assert "nonce" not in claims
        assert "auth_time" not in claims
        assert "preferred_username" not in claims

    async def test_ttl_override(self) -> None:
        """请求级 TTL 覆盖实例默认。"""
        claims = _claims(
            await _provider().issue_id_token(IdTokenSpec(subject="u", client_id="c", issuer=_ISSUER, ttl=30))
        )

        assert cast("Any", claims.get("exp")) - cast("Any", claims.get("iat")) == 30

    async def test_requires_subject_client_and_issuer(self) -> None:
        """主体 / 客户端 / 签发方任一为空即拒（10001）。"""
        provider = _provider()

        for spec in (
            IdTokenSpec(subject=" ", client_id="c", issuer=_ISSUER),
            IdTokenSpec(subject="u", client_id=" ", issuer=_ISSUER),
            IdTokenSpec(subject="u", client_id="c", issuer=" "),
        ):
            with pytest.raises(ParamError) as exc:
                await provider.issue_id_token(spec)
            self.assert_error(exc.value, code=10001)


class TestAccessToken(UnitCase):
    """IdP access token：受众 userinfo、类型、扩展声明、验签。"""

    async def test_emits_access_claims(self) -> None:
        """access token 受众固定 userinfo、类型 idp_access，扩展声明按需写入。"""
        token = await _provider().issue_access_token(
            AccessTokenSpec(
                subject="user-1",
                tenant_id="1001",
                client_id="third-party",
                issuer=_ISSUER,
                scopes=ConcurrentStableFrozenList(("openid", "profile")),
            )
        )
        claims = _claims(token)

        assert (claims.get("aud"), claims.get("typ")) == (OIDC_ACCESS_AUDIENCE, OIDC_TOKEN_TYPE_ACCESS)
        assert (claims.get("tenant_id"), claims.get("client_id"), claims.get("scope")) == (
            "1001",
            "third-party",
            "openid profile",
        )
        assert str(claims.get("jti")) != ""

    async def test_optional_claims_omitted(self) -> None:
        """未给租户 / 客户端 / scope 时不写入。"""
        claims = _claims(await _provider().issue_access_token(AccessTokenSpec(subject="u", issuer=_ISSUER)))

        assert "tenant_id" not in claims
        assert "client_id" not in claims
        assert "scope" not in claims

    async def test_requires_subject_and_issuer(self) -> None:
        """主体 / 签发方为空即拒（10001）。"""
        provider = _provider()

        for spec in (AccessTokenSpec(subject=" ", issuer=_ISSUER), AccessTokenSpec(subject="u", issuer=" ")):
            with pytest.raises(ParamError) as exc:
                await provider.issue_access_token(spec)
            self.assert_error(exc.value, code=10001)

    async def test_verify_returns_normalized_claims(self) -> None:
        """验签成功时回填主体 / 租户 / 客户端 / scope / 令牌 id。"""
        provider = _provider()
        token = await provider.issue_access_token(
            AccessTokenSpec(
                subject="user-1",
                tenant_id="1001",
                client_id="third-party",
                issuer=_ISSUER,
                scopes=ConcurrentStableFrozenList(("openid",)),
            )
        )

        verified = provider.verify_access_token(token, issuer=_ISSUER)

        assert (verified.subject, verified.tenant_id, verified.client_id) == ("user-1", "1001", "third-party")
        assert list(verified.scopes) == ["openid"]
        assert verified.token_id != ""

    async def test_verify_missing_optional_claims_degrade(self) -> None:
        """未带租户 / 客户端 / scope 时归一为空串与空集。"""
        provider = _provider()
        token = await provider.issue_access_token(AccessTokenSpec(subject="u", issuer=_ISSUER))

        verified = provider.verify_access_token(token, issuer=_ISSUER)

        assert (verified.tenant_id, verified.client_id, list(verified.scopes)) == ("", "", [])

    async def test_verify_rejects_wrong_issuer(self) -> None:
        """签发方不一致即拒（防跨租户串用）。"""
        provider = _provider()
        token = await provider.issue_access_token(AccessTokenSpec(subject="u", issuer=_ISSUER))

        with pytest.raises(AuthError):
            provider.verify_access_token(token, issuer="https://other.example.com")

    async def test_verify_rejects_wrong_type(self) -> None:
        """类型不是 idp_access 即拒（ID Token 不能当 access token 用）。"""
        provider = _provider()
        private_pem, _public = pem_pair("RS256")
        now = int(time.time())
        forged = jwt.encode(
            {"alg": "RS256", "kid": "usr-a"},
            {
                "iss": _ISSUER,
                "sub": "u-1",
                "aud": OIDC_ACCESS_AUDIENCE,
                "typ": "id_token",
                "jti": "j-1",
                "exp": now + 300,
                "iat": now,
            },
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError) as exc:
            provider.verify_access_token(forged, issuer=_ISSUER)
        self.assert_error(exc.value, code=20001, message="令牌类型不符")

    async def test_verify_rejects_missing_subject(self) -> None:
        """缺主体即拒（声明不全的令牌不能建会话）。"""
        provider = _provider()
        private_pem, _public = pem_pair("RS256")
        now = int(time.time())
        forged = jwt.encode(
            {"alg": "RS256", "kid": "usr-a"},
            {
                "iss": _ISSUER,
                "sub": "",
                "aud": OIDC_ACCESS_AUDIENCE,
                "typ": OIDC_TOKEN_TYPE_ACCESS,
                "jti": "j-1",
                "exp": now + 300,
                "iat": now,
            },
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError) as exc:
            provider.verify_access_token(forged, issuer=_ISSUER)
        self.assert_error(exc.value, code=20001, message="令牌声明缺失")


class TestKeysAndFactory(UnitCase):
    """密钥前缀、密钥选择与工厂。"""

    def test_kid_prefix_is_enforced(self) -> None:
        """Provider 密钥 kid 不带 usr- 前缀即拒。"""
        with pytest.raises(ConfigError) as exc:
            JwtOidcProvider(keys=[_key("svc-a")])

        self.assert_error(exc.value, code=40001, message="必须带 usr- 前缀")

    async def test_key_selection_errors(self) -> None:
        """多密钥未指定 / 未知 active_kid / 无私钥 三者都拒。"""
        with pytest.raises(ConfigError) as exc:
            await _provider("usr-a", "usr-b").issue_id_token(IdTokenSpec(subject="u", client_id="c", issuer=_ISSUER))
        self.assert_error(exc.value, code=40001, message="须显式配置 active_kid")

        with pytest.raises(ConfigError) as exc:
            await _provider("usr-a", active_kid="usr-missing").issue_access_token(
                AccessTokenSpec(subject="u", issuer=_ISSUER)
            )
        self.assert_error(exc.value, code=40001, message="active_kid 未配置私钥")

        with pytest.raises(ConfigError) as exc:
            await JwtOidcProvider(keys=[_key("usr-a", with_private=False)]).issue_access_token(
                AccessTokenSpec(subject="u", issuer=_ISSUER)
            )
        self.assert_error(exc.value, code=40001, message="未配置签名私钥")

    async def test_active_kid_selects_signing_key(self) -> None:
        """多密钥时按 active_kid 选签名密钥，公钥端点发布全部。"""
        provider = _provider("usr-old", "usr-new", active_kid="usr-new")

        token = await provider.issue_access_token(AccessTokenSpec(subject="u", issuer=_ISSUER))
        kids = [entry["kid"] for entry in cast("Any", provider.jwks()).get("keys")]

        assert provider.verify_access_token(token, issuer=_ISSUER).subject == "u"
        assert kids == ["usr-new", "usr-old"]

    async def test_factory_uses_security_keys_and_ttls(self) -> None:
        """工厂读安全配置的密钥与 Provider 配置的 TTL 构造。"""
        private_pem, public_pem = pem_pair("RS256")
        settings = Settings.model_validate(
            {
                "security": {
                    "keys": {"usr-1": {"algorithm": "RS256", "public_key": public_pem, "private_key": private_pem}},
                    "active_kid": "usr-1",
                },
                "oidc_provider": {"id_token_ttl_seconds": 120, "access_token_ttl_seconds": 90},
            }
        )

        provider = JwtOidcProviderFactory(settings).create()
        token = await provider.issue_access_token(AccessTokenSpec(subject="u-1", issuer=_ISSUER))
        claims = _claims(token)

        assert isinstance(provider, JwtOidcProvider)
        assert cast("Any", claims.get("exp")) - cast("Any", claims.get("iat")) == 90
