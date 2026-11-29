"""服务 JWT 边缘信任（Kiwi 2875）。

为什么钉住：这是**默认真实**的边缘信任实现——信任的唯一依据是入站服务 JWT 的有效签名，而不是任何可伪造
标记头。三条口径必须钉死：①无 / 非 Bearer / 空 Bearer 一律不信任；②验签失败不信任且原因可诊断；
③身份解析「身份头优先、服务 JWT 声明兜底」，兜底只认字符串租户（脏声明不得变成租户上下文）。
另外工厂在服务令牌实现为空时必须**拒绝装配**——否则「占位验签」会变成恒定信任。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import PluginError
from bms_core.edge import service_jwt as service_jwt_module
from bms_core.edge.service_jwt import ServiceJwtEdgeTrust, ServiceJwtEdgeTrustFactory
from bms_core.oauth.jwt import JwtServiceTokenIssuer
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.token import BaseServiceTokenIssuer, ServiceTokenSpec
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2875)


def _token_key(kid: str = "svc-a") -> TokenKey:
    """构造服务令牌密钥（进程内生成，同算法复用）。

    Args:
        kid: 密钥标识。

    Returns:
        TokenKey: 密钥。
    """
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid=kid, algorithm="RS256", public_key=public_pem, private_key=private_pem)


def _issuer(kid: str = "svc-a") -> JwtServiceTokenIssuer:
    """构造服务 JWT 自签实例。

    Args:
        kid: 签名密钥标识。

    Returns:
        JwtServiceTokenIssuer: 签发者。
    """
    return JwtServiceTokenIssuer(keys=[_token_key(kid)])


def _headers(token: str | None, **extra: str) -> ConcurrentStableDict[str, str]:
    """构造请求头（可选 Bearer 令牌）。

    Args:
        token: `Authorization` 原值（None 表示不带头）。
        **extra: 额外请求头。

    Returns:
        ConcurrentStableDict[str, str]: 请求头映射。
    """
    headers: ConcurrentStableDict[str, str] = ConcurrentStableDict(extra)
    if token is not None:
        headers.set("Authorization", token)
    return headers


class TestEvaluate(UnitCase):
    """入站判定：Bearer 解析 / 验签 / 身份兜底。"""

    async def test_valid_service_token_is_trusted(self) -> None:
        """有效服务 JWT 即信任，身份取身份头并以 JWT 主体与租户声明兜底。"""
        issuer = _issuer()
        token = await issuer.issue(ServiceTokenSpec(service="platform", tenant_id="1001"))
        trust = ServiceJwtEdgeTrust(issuer=issuer)

        decision = trust.evaluate(_headers(f"Bearer {token.access_token}", **{"X-User-Id": "42"}))

        assert decision.allowed is True
        assert decision.identity is not None
        assert decision.identity.user_id == 42
        assert decision.identity.service_identity == "platform"
        assert decision.identity.tenant_id == "1001"
        assert decision.reason == "service token verified"

    async def test_identity_header_tenant_wins(self) -> None:
        """身份头里的租户落 `tenant_code`，租户主键仍取服务 JWT 声明（两者互不顶替）。"""
        issuer = _issuer()
        token = await issuer.issue(ServiceTokenSpec(service="platform", tenant_id="1001"))
        trust = ServiceJwtEdgeTrust(issuer=issuer)

        decision = trust.evaluate(_headers(f"Bearer {token.access_token}", **{"X-Tenant-Id": "2002"}))

        assert decision.identity is not None
        assert decision.identity.tenant_code == "2002"
        assert decision.identity.tenant_id == "1001"

    async def test_service_identity_falls_back_to_claim(self) -> None:
        """无服务身份头时取服务 JWT 主体。"""
        issuer = _issuer()
        token = await issuer.issue(ServiceTokenSpec(service="txn"))
        trust = ServiceJwtEdgeTrust(issuer=issuer)

        decision = trust.evaluate(_headers(f"Bearer {token.access_token}"))

        assert decision.identity is not None
        assert decision.identity.service_identity == "txn"

    def test_missing_authorization_is_untrusted(self) -> None:
        """无鉴权头即不信任（内网直连不等于可信边缘）。"""
        decision = ServiceJwtEdgeTrust(issuer=_issuer()).evaluate(_headers(None, **{"X-User-Id": "42"}))

        assert decision.allowed is False
        assert decision.identity is None
        assert decision.reason == "missing service token"

    def test_non_bearer_scheme_is_untrusted(self) -> None:
        """非 Bearer 方案不信任（不猜别的凭证形态）。"""
        decision = ServiceJwtEdgeTrust(issuer=_issuer()).evaluate(_headers("Basic dXNlcjpwYXNz"))

        assert decision.allowed is False
        assert decision.reason == "missing service token"

    def test_empty_bearer_is_untrusted(self) -> None:
        """`Bearer` 后无令牌视同缺失。"""
        decision = ServiceJwtEdgeTrust(issuer=_issuer()).evaluate(_headers("Bearer    "))

        assert decision.allowed is False
        assert decision.reason == "missing service token"

    async def test_bearer_scheme_is_case_insensitive(self) -> None:
        """方案大小写不敏感。"""
        issuer = _issuer()
        token = await issuer.issue(ServiceTokenSpec(service="platform"))

        assert ServiceJwtEdgeTrust(issuer=issuer).evaluate(_headers(f"bearer {token.access_token}")).allowed is True

    async def test_invalid_token_is_untrusted_with_reason(self) -> None:
        """验签失败不信任，原因可诊断（不泄露细节给客户端，但决策里留痕）。"""
        decision = ServiceJwtEdgeTrust(issuer=_issuer()).evaluate(_headers("Bearer not-a-token"))

        assert decision.allowed is False
        assert decision.identity is None
        assert decision.reason

    async def test_token_signed_by_foreign_key_is_untrusted(self) -> None:
        """别家密钥签的令牌验不过（本地 JWKS 只认自己的公钥）。"""
        issuer = _issuer("svc-a")
        foreign = _issuer("svc-b")
        token = await foreign.issue(ServiceTokenSpec(service="platform"))

        assert ServiceJwtEdgeTrust(issuer=issuer).evaluate(_headers(f"Bearer {token.access_token}")).allowed is False

    async def test_non_string_tenant_claim_is_ignored(self) -> None:
        """服务 JWT 里的租户声明非字符串时不进身份（脏声明不得变成租户上下文）。"""
        issuer = _issuer()
        token = await issuer.issue(ServiceTokenSpec(service="platform"))
        claims = dict(issuer.verify(token.access_token).payload)
        claims["tenant_id"] = 1001
        private_pem, _public = pem_pair("RS256")
        forged = jwt.encode({"alg": "RS256", "kid": "svc-a"}, claims, RSAKey.import_key(private_pem))

        decision = ServiceJwtEdgeTrust(issuer=issuer).evaluate(_headers(f"Bearer {forged}"))

        assert decision.allowed is True
        assert decision.identity is not None
        assert decision.identity.tenant_id is None


class TestFactory(UnitCase):
    """工厂：服务令牌实现为空即拒，非空按配置解析。"""

    def test_empty_provider_is_rejected(self) -> None:
        """`[service_token].provider` 为空即拒绝装配（占位验签等于恒定信任）。"""
        settings = Settings.model_validate({"service_token": {"provider": ""}, "edge": {"provider": "service_jwt"}})

        with pytest.raises(PluginError) as exc:
            ServiceJwtEdgeTrustFactory(settings).create()

        self.assert_error(exc.value, code=40002, message="service_jwt")

    async def test_configured_provider_is_resolved(self) -> None:
        """按配置解析服务令牌签发者并用于验签（解析结果即信任依据）。"""
        settings = Settings.model_validate({"service_token": {"provider": "jwt"}, "edge": {"provider": "service_jwt"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        issuer = _issuer()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return issuer

        self.monkeypatch.setattr(service_jwt_module, "resolve_plugin", _resolve)

        trust = ServiceJwtEdgeTrustFactory(settings).create()
        token = await issuer.issue(ServiceTokenSpec(service="platform"))
        decision = trust.evaluate(_headers(f"Bearer {token.access_token}"))

        assert list(recorded) == [("service_token", "jwt", BaseServiceTokenIssuer.contract_version)]
        assert decision.allowed is True
        assert trust.plugin_name == "service_jwt"

    def test_plugin_key(self) -> None:
        """工厂登记在边缘信任域下，实现名为 service_jwt。"""
        assert ServiceJwtEdgeTrustFactory.plugin_key == "edge"
        assert ServiceJwtEdgeTrustFactory.plugin_name == "service_jwt"
        assert ServiceJwtEdgeTrust.plugin_name == "service_jwt"
