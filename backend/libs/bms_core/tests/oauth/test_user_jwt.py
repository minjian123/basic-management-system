"""用户双 token 自签（Kiwi 2801）：同会话双令牌 / 有效期 / 类型强校验 / 密钥前缀 / 工厂。

为什么钉住：access 与 refresh 必须同 `jti`（= 会话 id）——这是「刷新时只续期同一会话」的前提，写错会
每刷新一次就长出一个新会话，会话表与 Redis 标记永久对不上；`remember_me=false` 要落到会话级有效期
（否则「不记住我」等于没生效）；验签的类型强校验若缺省放行，refresh 就能直接当访问令牌用。
"""

from __future__ import annotations

import time
from dataclasses import FrozenInstanceError
from typing import Any, cast

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError, ParamError
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.user_jwt import JwtUserTokenIssuer, JwtUserTokenIssuerFactory
from bms_core.oauth.user_token import USER_TOKEN_TYPE_ACCESS, USER_TOKEN_TYPE_REFRESH, UserTokenSpec
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2801)

_ACCESS_TTL = 1800
_REFRESH_TTL = 1209600
_SESSION_TTL = 86400


def _key(kid: str = "usr-a", *, with_private: bool = True) -> TokenKey:
    """按测试密钥对构造用户令牌密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid=kid, algorithm="RS256", public_key=public_pem, private_key=private_pem if with_private else "")


def _issuer(*kids: str, active_kid: str = "") -> JwtUserTokenIssuer:
    """构造用户令牌签发者（缺省 TTL 与架构口径一致；未指定 kid 时用 `usr-a`）。"""
    effective = kids or ("usr-a",)
    return JwtUserTokenIssuer(
        keys=[_key(kid) for kid in effective],
        active_kid=active_kid,
        access_ttl=_ACCESS_TTL,
        refresh_ttl=_REFRESH_TTL,
        session_refresh_ttl=_SESSION_TTL,
    )


class TestIssuePair(UnitCase):
    """双令牌签发：同会话、类型、有效期、扩展声明。"""

    async def test_access_and_refresh_share_session_id(self) -> None:
        """两枚令牌同 `jti`（会话 id），类型分别为 access / refresh。"""
        issuer = _issuer()

        pair = await issuer.issue_pair(UserTokenSpec(subject="user-1", session_id="session-1"))
        access = issuer.verify(pair.access_token, expected_type=USER_TOKEN_TYPE_ACCESS)
        refresh = issuer.verify(pair.refresh_token, expected_type=USER_TOKEN_TYPE_REFRESH)

        assert (
            access.payload.get("jti"),
            refresh.payload.get("jti"),
            pair.session_id,
        ) == ("session-1", "session-1", "session-1")
        assert (access.payload.get("type"), refresh.payload.get("type")) == ("access", "refresh")
        assert (pair.expires_in, pair.refresh_expires_in) == (_ACCESS_TTL, _REFRESH_TTL)

    async def test_remember_me_switches_refresh_ttl(self) -> None:
        """`remember_me=false` 取会话级 refresh 有效期；未配置会话级则回落常规。"""
        issuer = _issuer()

        remembered = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))
        session = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1", remember_me=False))
        fallback = await JwtUserTokenIssuer(keys=[_key()], access_ttl=_ACCESS_TTL, refresh_ttl=_REFRESH_TTL).issue_pair(
            UserTokenSpec(subject="u-1", session_id="s-1", remember_me=False)
        )

        assert remembered.refresh_expires_in == _REFRESH_TTL
        assert session.refresh_expires_in == _SESSION_TTL
        assert fallback.refresh_expires_in == _REFRESH_TTL

    async def test_optional_claims_written_when_given(self) -> None:
        """租户与 scope 按需写入（未给则不出现）。"""
        issuer = _issuer()

        plain = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))
        rich = await issuer.issue_pair(
            UserTokenSpec(
                subject="u-1",
                session_id="s-1",
                tenant_id="1001",
                scopes=ConcurrentStableFrozenList(("api:read",)),
            )
        )

        plain_claims = issuer.verify(plain.access_token, expected_type=USER_TOKEN_TYPE_ACCESS).payload
        rich_claims = issuer.verify(rich.access_token, expected_type=USER_TOKEN_TYPE_ACCESS).payload
        assert plain_claims.get("tenant_id") is None
        assert plain_claims.get("scope") is None
        assert rich_claims.get("tenant_id") == "1001"
        assert rich_claims.get("scope") == "api:read"
        assert list(rich.scopes) == ["api:read"]

    async def test_blank_subject_or_session_is_param_error(self) -> None:
        """主体 / 会话 id 为空即拒（10001），不签出无主令牌。"""
        issuer = _issuer()

        with pytest.raises(ParamError) as exc:
            await issuer.issue_pair(UserTokenSpec(subject="  ", session_id="s-1"))
        self.assert_error(exc.value, code=10001, message="缺少主体或会话 id")

        with pytest.raises(ParamError):
            await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id=" "))


class TestVerify(UnitCase):
    """验签：类型强校验、签名、声明缺失。"""

    async def test_rejects_type_mismatch(self) -> None:
        """refresh 以 access 期望校验即拒（防刷新令牌直接当访问令牌）。"""
        issuer = _issuer()
        pair = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))

        with pytest.raises(AuthError) as exc:
            issuer.verify(pair.refresh_token, expected_type=USER_TOKEN_TYPE_ACCESS)

        self.assert_error(exc.value, code=20001, message="令牌类型不符")

    async def test_rejects_token_signed_by_other_key(self) -> None:
        """别的密钥签的令牌验不过。"""
        issuer = _issuer()
        other = _issuer("usr-b")
        pair = await other.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))

        with pytest.raises(AuthError):
            issuer.verify(pair.access_token, expected_type=USER_TOKEN_TYPE_ACCESS)

    async def test_rejects_missing_subject_or_jti(self) -> None:
        """声明缺主体或 `jti` 即拒（会话标识是刷新与吊销的锚点）。"""
        issuer = _issuer()
        pair = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))
        # 用同一密钥重签一枚缺 `jti` 的令牌：签名合法、声明不全
        private_pem, _public = pem_pair("RS256")
        stripped = jwt.encode(
            {"alg": "RS256", "kid": "usr-a"},
            {
                "iss": "bms",
                "sub": "user-1",
                "aud": "api",
                "type": "access",
                "exp": int(time.time()) + 300,
                "iat": int(time.time()),
            },
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError) as exc:
            issuer.verify(stripped, expected_type=USER_TOKEN_TYPE_ACCESS)
        self.assert_error(exc.value, code=20001, message="令牌声明缺失")

        assert pair.access_token != stripped


class TestKeysAndFactory(UnitCase):
    """密钥前缀、密钥选择与工厂。"""

    def test_kid_prefix_is_enforced(self) -> None:
        """用户令牌密钥 kid 不带 `usr-` 前缀即拒（公钥端点靠它区分用途）。"""
        with pytest.raises(ConfigError) as exc:
            JwtUserTokenIssuer(keys=[_key("svc-a")], access_ttl=1, refresh_ttl=2)

        self.assert_error(exc.value, code=40001, message="必须带 usr- 前缀")

    async def test_key_selection_errors(self) -> None:
        """多密钥未指定 / 未知 `active_kid` / 无私钥 三者都拒。"""
        with pytest.raises(ConfigError) as exc:
            await _issuer("usr-a", "usr-b").issue_pair(UserTokenSpec(subject="u", session_id="s"))
        self.assert_error(exc.value, code=40001, message="须显式配置 active_kid")

        with pytest.raises(ConfigError) as exc:
            await _issuer("usr-a", active_kid="usr-missing").issue_pair(UserTokenSpec(subject="u", session_id="s"))
        self.assert_error(exc.value, code=40001, message="active_kid 未配置私钥")

        with pytest.raises(ConfigError) as exc:
            await JwtUserTokenIssuer(keys=[_key("usr-a", with_private=False)], access_ttl=1, refresh_ttl=2).issue_pair(
                UserTokenSpec(subject="u", session_id="s")
            )
        self.assert_error(exc.value, code=40001, message="未配置签名私钥")

    async def test_active_kid_selects_signing_key(self) -> None:
        """多密钥时按 `active_kid` 选签名密钥，公钥端点仍发布全部。"""
        issuer = _issuer("usr-old", "usr-new", active_kid="usr-new")

        pair = await issuer.issue_pair(UserTokenSpec(subject="u", session_id="s"))
        kids = [entry["kid"] for entry in cast("Any", issuer.jwks()).get("keys")]

        assert issuer.verify(pair.access_token, expected_type=USER_TOKEN_TYPE_ACCESS).subject == "u"
        assert kids == ["usr-new", "usr-old"]

    async def test_factory_uses_security_keys_and_ttls(self) -> None:
        """工厂按 `[security]` 的密钥与 TTL 构造（access 分钟 / refresh 天 / 会话级小时换算）。"""
        private_pem, public_pem = pem_pair("RS256")
        settings = Settings.model_validate(
            {
                "security": {
                    "keys": {"usr-1": {"algorithm": "RS256", "public_key": public_pem, "private_key": private_pem}},
                    "active_kid": "usr-1",
                    "access_token_expire_minutes": 30,
                    "refresh_token_expire_days": 14,
                    "session_refresh_expire_hours": 24,
                }
            }
        )

        issuer = JwtUserTokenIssuerFactory(settings).create()
        pair = await issuer.issue_pair(UserTokenSpec(subject="u-1", session_id="s-1"))

        assert (pair.expires_in, pair.refresh_expires_in) == (1800, 1209600)
        assert issuer.verify(pair.access_token, expected_type=USER_TOKEN_TYPE_ACCESS).subject == "u-1"

    def test_pair_is_frozen(self) -> None:
        """签发结果不可变。"""
        from bms_core.oauth.user_token import UserTokenPair

        pair = UserTokenPair(access_token="a", refresh_token="r")

        with pytest.raises(FrozenInstanceError):
            pair.access_token = "other"  # type: ignore[misc]
