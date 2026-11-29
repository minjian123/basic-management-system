"""服务 JWT 自签（Kiwi 2798）：声明契约 / 密钥选择 / 本地验签 / 公钥分发 / 工厂。

为什么钉住：服务令牌是服务间东西向调用的身份凭证。声明少一个 service 类型或 service 受众，入站校验就
只能靠「是谁签的」判断，跨类令牌串用拦不住；active_kid 选择写错会在密钥轮换期签出「验不过的令牌」；
jwks 若漏掉旧公钥，轮换窗口内的在途调用会整批 401。密钥由测试助手在进程内生成，不打外部服务。
"""

# pyright: reportUnnecessaryCast=false

from __future__ import annotations

import base64
import json
from typing import Any, cast

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError
from bms_core.oauth.jwt import JwtServiceTokenIssuer, JwtServiceTokenIssuerFactory
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.token import (
    SERVICE_DOMAIN_CLAIM,
    SERVICE_TOKEN_TYPE,
    TOKEN_AUDIENCE_SERVICE,
    ServiceTokenSpec,
)
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2798)


def _key(kid: str, *, with_private: bool = True) -> TokenKey:
    """按测试密钥对构造服务令牌密钥。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid=kid, algorithm="RS256", public_key=public_pem, private_key=private_pem if with_private else "")


def _issuer(*kids: str, active_kid: str = "", ttl: int = 300) -> JwtServiceTokenIssuer:
    """构造自签实例（默认签发方 bms；未指定 kid 时用 svc-a）。"""
    effective = kids or ("svc-a",)
    return JwtServiceTokenIssuer(keys=[_key(kid) for kid in effective], active_kid=active_kid, ttl=ttl)


def _header(token: str) -> ConcurrentStableDict[str, object]:
    """解出 JWT 头（只看算法与 kid，不验签、不读载荷）。"""
    part = token.split(".", 1)[0]
    padding = "=" * (-len(part) % 4)
    return ConcurrentStableDict(cast("Any", json.loads(base64.urlsafe_b64decode(part + padding))))


class TestIssue(UnitCase):
    """签发：固定声明 + 扩展声明 + TTL。"""

    async def test_emits_service_claims(self) -> None:
        """固定声明齐备：签发方 / 主体 / 受众 / 类型 / 服务标识 / 令牌 id / 时间。"""
        issuer = _issuer("svc-a")

        token = await issuer.issue(
            ServiceTokenSpec(service="platform", scopes=ConcurrentStableFrozenList(("user:read",)))
        )
        claims = issuer.verify(token.access_token).payload

        assert claims.get("iss") == "bms"
        assert claims.get("sub") == "platform"
        assert claims.get("aud") == TOKEN_AUDIENCE_SERVICE
        assert claims.get("typ") == SERVICE_TOKEN_TYPE
        assert claims.get("service") == "platform"
        assert claims.get("scope") == "user:read"
        assert str(claims.get("jti")) != ""
        assert (token.token_type, token.expires_in) == ("Bearer", 300)
        assert list(token.scopes) == ["user:read"]

    async def test_optional_claims_only_when_given(self) -> None:
        """租户 / 业务域按需写入（未给则不出现在令牌里）。"""
        issuer = _issuer("svc-a")

        plain = await issuer.issue(ServiceTokenSpec(service="platform"))
        rich = await issuer.issue(
            ServiceTokenSpec(
                service="platform",
                tenant_id="1001",
                domains=ConcurrentStableFrozenList(("user", "dept")),
            )
        )

        plain_claims = issuer.verify(plain.access_token).payload
        rich_claims = issuer.verify(rich.access_token).payload
        assert plain_claims.get("tenant_id") is None
        assert plain_claims.get(SERVICE_DOMAIN_CLAIM) is None
        assert rich_claims.get("tenant_id") == "1001"
        assert rich_claims.get(SERVICE_DOMAIN_CLAIM) == "user dept"

    async def test_spec_ttl_overrides_default(self) -> None:
        """请求级 TTL 覆盖实例默认值（短任务用更短令牌）。"""
        issuer = _issuer("svc-a", ttl=300)

        token = await issuer.issue(ServiceTokenSpec(service="platform", ttl=60))

        assert token.expires_in == 60


class TestVerify(UnitCase):
    """本地验签：受众 / 签名 / 声明。"""

    async def test_rejects_token_signed_by_other_key(self) -> None:
        """别的密钥签的同内容令牌验不过（公钥与 kid 均不匹配）。"""
        issuer = _issuer("svc-a")
        other = _issuer("svc-b")

        forged = await other.issue(ServiceTokenSpec(service="platform"))

        with pytest.raises(AuthError):
            issuer.verify(forged.access_token)

    async def test_rejects_token_with_wrong_audience(self) -> None:
        """受众不是 service 即拒（用户令牌不能当服务令牌）。"""
        issuer = _issuer("svc-a")
        private_pem, _public = pem_pair("RS256")
        foreign = jwt.encode(
            {"alg": "RS256", "kid": "svc-a"},
            {"iss": "bms", "sub": "user-1", "aud": "api", "exp": 4102444800, "iat": 1},
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError):
            issuer.verify(foreign)


class TestSigningKeySelection(UnitCase):
    """签名密钥选择：active_kid / 单密钥 / 多密钥 / 无密钥。"""

    async def test_single_key_is_used_automatically(self) -> None:
        """只有一把签名私钥时无需 active_kid。"""
        issuer = _issuer("svc-a")

        token = await issuer.issue(ServiceTokenSpec(service="platform"))

        assert issuer.verify(token.access_token).subject == "platform"

    async def test_active_kid_selects_key(self) -> None:
        """多密钥时按 active_kid 选择签名密钥（轮换期签新键、验旧键）。"""
        issuer = _issuer("svc-old", "svc-new", active_kid="svc-new")

        token = await issuer.issue(ServiceTokenSpec(service="platform"))

        assert _header(token.access_token).get("kid") == "svc-new"
        kids = [entry["kid"] for entry in cast("Any", issuer.jwks()).get("keys")]
        assert kids == ["svc-new", "svc-old"]

    async def test_multiple_keys_without_active_kid_is_rejected(self) -> None:
        """多把签名私钥但未指定 active_kid 即拒（不猜哪把）。"""
        issuer = _issuer("svc-a", "svc-b")

        with pytest.raises(ConfigError) as exc:
            await issuer.issue(ServiceTokenSpec(service="platform"))

        self.assert_error(exc.value, code=40001, message="须显式配置 active_kid")

    async def test_unknown_active_kid_is_rejected(self) -> None:
        """active_kid 指向没有私钥的密钥即拒。"""
        issuer = _issuer("svc-a", active_kid="svc-missing")

        with pytest.raises(ConfigError) as exc:
            await issuer.issue(ServiceTokenSpec(service="platform"))

        self.assert_error(exc.value, code=40001, message="active_kid 未配置私钥")

    async def test_no_signing_key_is_rejected(self) -> None:
        """只有公钥（验签侧）时签发即拒。"""
        issuer = JwtServiceTokenIssuer(keys=[_key("svc-a", with_private=False)])

        with pytest.raises(ConfigError) as exc:
            await issuer.issue(ServiceTokenSpec(service="platform"))

        self.assert_error(exc.value, code=40001, message="未配置签名私钥")


class TestFactory(UnitCase):
    """工厂：构造不因无密钥而拒，签发时才报错。"""

    def test_constructs_without_failing_on_key_absence(self) -> None:
        """密钥缺失不在构造期拒绝（纯验签方只需公钥；签发时才报错）。"""
        issuer = JwtServiceTokenIssuerFactory(Settings()).create()

        assert isinstance(issuer, JwtServiceTokenIssuer)
        assert issuer.plugin_name == "jwt"

    async def test_signs_with_configured_keys(self) -> None:
        """配置了密钥与 active_kid 时可直接签发并自验。"""
        private_pem, public_pem = pem_pair("RS256")
        settings = Settings.model_validate(
            {
                "service_token": {
                    "keys": {"svc-1": {"algorithm": "RS256", "public_key": public_pem, "private_key": private_pem}},
                    "active_kid": "svc-1",
                    "ttl_seconds": 120,
                }
            }
        )

        issuer = JwtServiceTokenIssuerFactory(settings).create()
        token = await issuer.issue(ServiceTokenSpec(service="platform"))

        assert token.expires_in == 120
        assert issuer.verify(token.access_token).subject == "platform"
        assert "svc-1" in [entry["kid"] for entry in cast("Any", issuer.jwks()).get("keys")]
