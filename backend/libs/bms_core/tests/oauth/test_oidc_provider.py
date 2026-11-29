"""OIDC Provider 契约与发现文档（Kiwi 2802）：常量 / 两类签发请求 / 校验结果 / Discovery 字段。

为什么钉住：BMS 兼作 IdP 时，Discovery 文档是第三方 RP 唯一的「怎么接」依据——`response_types_supported`
多写一种就是声称支持未实现的流程；`code_challenge_methods_supported` 漏写会让 PKCE 客户端直接拒接；
两类令牌的 `typ` / `aud` 常量是「ID Token 与 userinfo access token 不串用」的唯一依据。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.oauth import oidc_provider as oidc_provider_module
from bms_core.oauth.oidc_provider import (
    DEFAULT_AUTHORIZATION_CODE_TTL,
    DEFAULT_ID_TOKEN_TTL,
    DEFAULT_IDP_ACCESS_TTL,
    OIDC_ACCESS_AUDIENCE,
    OIDC_CODE_NAMESPACE,
    OIDC_DEFAULT_SCOPES,
    OIDC_GRANT_AUTHORIZATION_CODE,
    OIDC_PROVIDER_KEY,
    OIDC_RESPONSE_TYPE_CODE,
    OIDC_TOKEN_TYPE_ACCESS,
    OIDC_TOKEN_TYPE_ID,
    AccessTokenSpec,
    BaseOidcProvider,
    IdTokenSpec,
    OidcAccessClaims,
    build_discovery_document,
    get_oidc_provider,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2802)

_ISSUER = "https://bms.example.com/api/v1/oidc"


def _request() -> Any:
    """构造带装配配置的请求对象。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestConstants(UnitCase):
    """协议常量：scope / 响应类型 / 授权类型 / 令牌类型 / 受众 / TTL。"""

    def test_scopes_and_flow(self) -> None:
        """默认 scope 三项；只支持授权码响应类型与授权码授权类型。"""
        assert list(OIDC_DEFAULT_SCOPES) == ["openid", "profile", "email"]
        assert OIDC_RESPONSE_TYPE_CODE == "code"
        assert OIDC_GRANT_AUTHORIZATION_CODE == "authorization_code"

    def test_token_types_and_audience(self) -> None:
        """ID Token 与 IdP access token 的类型值不同；access 受众固定 userinfo。"""
        assert (OIDC_TOKEN_TYPE_ID, OIDC_TOKEN_TYPE_ACCESS) == ("id_token", "idp_access")
        assert OIDC_ACCESS_AUDIENCE == "userinfo"
        assert OIDC_TOKEN_TYPE_ID != OIDC_TOKEN_TYPE_ACCESS

    def test_code_namespace_is_isolated(self) -> None:
        """授权码命名空间与 SSO `state` 隔离（互不覆盖）。"""
        assert OIDC_CODE_NAMESPACE == "oidccode"
        assert OIDC_CODE_NAMESPACE != "idpstate"

    def test_ttls(self) -> None:
        """授权码一次性短效 60 秒；两类令牌 300 秒。"""
        assert (DEFAULT_AUTHORIZATION_CODE_TTL, DEFAULT_ID_TOKEN_TTL, DEFAULT_IDP_ACCESS_TTL) == (60, 300, 300)

    def test_contract_keys(self) -> None:
        """契约键与注册表键一致。"""
        assert (BaseOidcProvider.key, BaseOidcProvider.plugin_key) == (OIDC_PROVIDER_KEY, OIDC_PROVIDER_KEY)


class TestSpecs(UnitCase):
    """两类签发请求与校验结果契约。"""

    def test_id_token_spec_defaults(self) -> None:
        """ID Token 请求的可选声明缺省为空，TTL 缺省交给实现。"""
        spec = IdTokenSpec(subject="u-1", client_id="c-1", issuer=_ISSUER)

        assert (spec.nonce, spec.preferred_username, spec.name) == ("", "", "")
        assert (spec.auth_time, spec.ttl) == (0, None)

    def test_access_token_spec_defaults(self) -> None:
        """access token 请求的租户 / 客户端 /  issuer 缺省为空串。"""
        spec = AccessTokenSpec(subject="u-1")

        assert (spec.tenant_id, spec.client_id, spec.issuer) == ("", "", "")
        assert list(spec.scopes) == []
        assert spec.ttl is None

    def test_access_claims_defaults(self) -> None:
        """校验结果的扩展声明缺省为空（未签发就不该有值）。"""
        claims = OidcAccessClaims(subject="u-1")

        assert (claims.tenant_id, claims.client_id, claims.token_id) == ("", "", "")
        assert list(claims.scopes) == []
        assert dict(claims.payload) == {}

    def test_specs_are_frozen(self) -> None:
        """签发请求不可变。"""
        spec = AccessTokenSpec(subject="u-1")

        with pytest.raises(Exception, match="cannot assign"):
            spec.subject = "other"  # type: ignore[misc]


class TestDiscoveryDocument(UnitCase):
    """发现文档：标准字段与可配置项。"""

    def test_standard_fields(self) -> None:
        """四端点、issuer 与标准能力声明齐备（第三方 RP 据此接入）。"""
        document = build_discovery_document(
            issuer=_ISSUER,
            authorization_endpoint=f"{_ISSUER}/authorize",
            token_endpoint=f"{_ISSUER}/token",
            userinfo_endpoint=f"{_ISSUER}/userinfo",
            jwks_uri=f"{_ISSUER}/jwks.json",
        )

        assert document.get("issuer") == _ISSUER
        assert document.get("authorization_endpoint") == f"{_ISSUER}/authorize"
        assert document.get("token_endpoint") == f"{_ISSUER}/token"
        assert document.get("userinfo_endpoint") == f"{_ISSUER}/userinfo"
        assert document.get("jwks_uri") == f"{_ISSUER}/jwks.json"
        assert document.get("response_types_supported") == [OIDC_RESPONSE_TYPE_CODE]
        assert document.get("grant_types_supported") == [OIDC_GRANT_AUTHORIZATION_CODE]
        assert document.get("code_challenge_methods_supported") == ["S256"]
        assert document.get("subject_types_supported") == ["public"]
        assert "nonce" in cast("Any", document.get("claims_supported"))

    def test_defaults_and_overrides(self) -> None:
        """scope 与算法缺省取登记值，可按租户覆盖。"""
        defaults = build_discovery_document(
            issuer=_ISSUER,
            authorization_endpoint="a",
            token_endpoint="t",
            userinfo_endpoint="u",
            jwks_uri="j",
        )
        overridden = build_discovery_document(
            issuer=_ISSUER,
            authorization_endpoint="a",
            token_endpoint="t",
            userinfo_endpoint="u",
            jwks_uri="j",
            scopes=ConcurrentStableList(("openid",)),
            algorithms=ConcurrentStableList(("ES256",)),
        )

        assert defaults.get("scopes_supported") == ["openid", "profile", "email"]
        assert defaults.get("id_token_signing_alg_values_supported") == ["RS256", "ES256"]
        assert overridden.get("scopes_supported") == ["openid"]
        assert overridden.get("id_token_signing_alg_values_supported") == ["ES256"]


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_with_contract_version(self) -> None:
        """提供者按配置解析并校验契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(oidc_provider_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_oidc_provider(_request()) is cast("Any", sentinel)
        assert list(calls) == [(OIDC_PROVIDER_KEY, settings.oidc_provider.provider, BaseOidcProvider.contract_version)]

    def test_spec_carries_scope(self) -> None:
        """access token 请求可带 scope（写入 `scope` 声明）。"""
        spec = AccessTokenSpec(subject="u-1", scopes=ConcurrentStableFrozenList(("openid", "profile")))

        assert list(spec.scopes) == ["openid", "profile"]
