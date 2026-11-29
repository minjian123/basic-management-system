"""开放接口占位实现（Kiwi 2795）：一个放行型占位 + 三个 fail-closed 占位。

为什么钉住：占位实现分两类，混了就是安全事故——`NullScopeChecker` 恒定放行是**已登记**的占位语义
（未接入 scope 体系时放开），而用户令牌 / OIDC Provider 的占位是 **fail-closed**（未配置真实实现即拒），
把后者改成「返回空令牌」就等于任何字符串都能当有效令牌用。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import AuthError, ConfigError
from bms_core.oauth.base import NULL_ACCESS_TOKEN, ClientCredentials
from bms_core.oauth.null import (
    NullOAuthServer,
    NullOidcProvider,
    NullScopeChecker,
    NullServiceTokenIssuer,
    NullTokenVerifier,
    NullUserTokenIssuer,
)
from bms_core.oauth.oidc_provider import AccessTokenSpec, IdTokenSpec
from bms_core.oauth.token import ServiceTokenSpec
from bms_core.oauth.user_token import UserTokenSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2795)


class TestPermissivePlaceholders(UnitCase):
    """放行型占位：固定占位值，供未接入真实实现的链路跑通。"""

    def test_all_placeholders_are_null_objects(self) -> None:
        """六个占位实现都走空对象轨（装配期按空对象识别）。"""
        for placeholder in (
            NullOAuthServer(),
            NullScopeChecker(),
            NullServiceTokenIssuer(),
            NullTokenVerifier(),
            NullUserTokenIssuer(),
            NullOidcProvider(),
        ):
            assert isinstance(placeholder, BaseNullObject), type(placeholder).__name__

    async def test_oauth_server_issues_null_token(self) -> None:
        """占位服务端固定返回占位令牌，撤销是空操作。"""
        server = NullOAuthServer()

        token = await server.issue_token(ClientCredentials(client_id="app", client_secret="s"))
        await server.revoke("at-1")

        assert (token.access_token, token.expires_in, list(token.scopes)) == (NULL_ACCESS_TOKEN, 0, [])

    def test_scope_checker_allows_everything(self) -> None:
        """占位 scope 校验恒定允许（未接入 scope 体系时的登记语义）。"""
        checker = NullScopeChecker()

        assert checker.check([], "open:write") is True
        assert checker.check(["open:read"], "open:write") is True

    async def test_null_service_token_issuer(self) -> None:
        """服务令牌占位：占位令牌回填 scope、空 JWKS、占位声明。"""
        issuer = NullServiceTokenIssuer()
        spec = ServiceTokenSpec(service="platform", scopes=ConcurrentStableFrozenList(("user:read",)))

        token = await issuer.issue(spec)
        claims = issuer.verify("any-token")

        assert token.access_token == NULL_ACCESS_TOKEN
        assert list(token.scopes) == ["user:read"]
        assert dict(issuer.jwks()) == {"keys": []}
        assert (claims.subject, claims.issuer, list(claims.audience)) == ("null-service", "null", ["service"])

    async def test_null_token_verifier(self) -> None:
        """统一校验占位：恒定返回占位声明，受众回填为期望受众。"""
        verified = await NullTokenVerifier().verify("any-token", audience="api")

        assert verified.subject == "null-subject"
        assert list(verified.audience) == ["api"]


class TestFailClosedPlaceholders(UnitCase):
    """fail-closed 占位：未配置真实实现即拒（不得静默放行）。"""

    def _user_spec(self) -> UserTokenSpec:
        """拼用户令牌签发请求。"""
        return UserTokenSpec(subject="user-1", session_id="session-1")

    async def test_user_token_issuer_refuses_to_sign(self) -> None:
        """用户令牌占位拒绝签发（40001），且验签恒拒（20001）、JWKS 为空。"""
        issuer = NullUserTokenIssuer()

        with pytest.raises(ConfigError) as exc:
            await issuer.issue_pair(self._user_spec())
        self.assert_error(exc.value, code=40001, message="未配置")

        with pytest.raises(AuthError) as exc:
            issuer.verify("any-token", expected_type="access")
        self.assert_error(exc.value, code=20001)

        assert dict(issuer.jwks()) == {"keys": []}

    async def test_oidc_provider_refuses_to_sign_and_verify(self) -> None:
        """OIDC Provider 占位拒绝签发两类令牌，并拒绝验签 access token。"""
        provider = NullOidcProvider()

        with pytest.raises(ConfigError) as exc:
            await provider.issue_id_token(IdTokenSpec(subject="u-1", client_id="c", issuer="https://bms"))
        self.assert_error(exc.value, code=40001, message="未配置")

        with pytest.raises(ConfigError) as exc:
            await provider.issue_access_token(AccessTokenSpec(subject="u-1", issuer="https://bms"))
        self.assert_error(exc.value, code=40001, message="未配置")

        with pytest.raises(AuthError) as exc:
            provider.verify_access_token("any-token", issuer="https://bms")
        self.assert_error(exc.value, code=20001)

        assert dict(provider.jwks()) == {"keys": []}
