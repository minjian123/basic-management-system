"""统一令牌校验（Kiwi 2799）：按期望受众分流 / 声明归一 / 受众未登记 / 依赖注入优先级。

为什么钉住：这是入站鉴权的唯一分叉点。受众由调用方声明而不是从票据里读——写反了用户令牌就能当服务
身份用（越权调东向接口）；归一化把 scope / 业务域拆成集合，拆错会让能力域判定恒假；提供者若总取
「最后装配那家的实例」，多服务同进程时会出现「拿别家配置验签」的偶发 401。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ParamError
from bms_core.idp.base import IdentityClaims
from bms_core.oauth import verify as verify_module
from bms_core.oauth.jwt import JwtServiceTokenIssuer
from bms_core.oauth.keys import TokenKey
from bms_core.oauth.null import NullUserTokenIssuer
from bms_core.oauth.token import ServiceTokenSpec
from bms_core.oauth.user_jwt import JwtUserTokenIssuer
from bms_core.oauth.user_token import UserTokenSpec
from bms_core.oauth.verify import (
    UnifiedTokenVerifier,
    UnifiedTokenVerifierFactory,
    VerifiedToken,
    _from_claims,
    get_token_verifier,
)
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2799)


def _service_key() -> TokenKey:
    """服务令牌密钥（kid 无前缀要求）。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid="svc-a", algorithm="RS256", public_key=public_pem, private_key=private_pem)


def _user_key() -> TokenKey:
    """用户令牌密钥（kid 必须带 usr- 前缀）。"""
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid="usr-a", algorithm="RS256", public_key=public_pem, private_key=private_pem)


def _service_issuer() -> JwtServiceTokenIssuer:
    """服务令牌签发者。"""
    return JwtServiceTokenIssuer(keys=[_service_key()], ttl=300)


def _user_issuer() -> JwtUserTokenIssuer:
    """用户令牌签发者（access 30 分钟、refresh 14 天、会话级 24 小时）。"""
    return JwtUserTokenIssuer(
        keys=[_user_key()],
        access_ttl=1800,
        refresh_ttl=1209600,
        session_refresh_ttl=86400,
    )


class TestRouting(UnitCase):
    """受众分流：service 走服务 JWKS，api 走用户 JWKS。"""

    async def test_service_audience_is_normalized(self) -> None:
        """服务令牌按服务受众校验，scope / 业务域 / 租户 / 令牌 id 全部归一。"""
        service_issuer = _service_issuer()
        verifier = UnifiedTokenVerifier(service_issuer=service_issuer, user_token_issuer=NullUserTokenIssuer())
        token = await service_issuer.issue(
            ServiceTokenSpec(
                service="platform",
                scopes=ConcurrentStableFrozenList(("user:read", "dept:read")),
                domains=ConcurrentStableFrozenList(("user",)),
                tenant_id="1001",
            )
        )

        verified = await verifier.verify(token.access_token, audience="service")

        assert verified.subject == "platform"
        assert verified.token_type == "service"
        assert verified.service == "platform"
        assert list(verified.scopes) == ["user:read", "dept:read"]
        assert list(verified.domains) == ["user"]
        assert verified.tenant_id == "1001"
        assert verified.token_id != ""

    async def test_api_audience_requires_access_type(self) -> None:
        """用户令牌按 api 受众校验，类型强校验为 access（refresh 不得当访问令牌）。"""
        user_issuer = _user_issuer()
        verifier = UnifiedTokenVerifier(service_issuer=_service_issuer(), user_token_issuer=user_issuer)
        pair = await user_issuer.issue_pair(UserTokenSpec(subject="user-1", session_id="session-1"))

        verified = await verifier.verify(pair.access_token, audience="api")

        assert verified.subject == "user-1"
        assert verified.token_type == "access"
        assert verified.service == ""
        assert list(verified.domains) == []
        with pytest.raises(AuthError):
            await verifier.verify(pair.refresh_token, audience="api")

    async def test_cross_class_tokens_are_rejected(self) -> None:
        """服务令牌以 api 期望校验即拒（受众隔离不可绕过）。"""
        verifier = UnifiedTokenVerifier(service_issuer=_service_issuer(), user_token_issuer=_user_issuer())
        service_token = await _service_issuer().issue(ServiceTokenSpec(service="platform"))

        with pytest.raises(AuthError):
            await verifier.verify(service_token.access_token, audience="api")

    async def test_unknown_audience_is_param_error(self) -> None:
        """未登记的受众即参数错误 10001（不猜默认受众）。"""
        verifier = UnifiedTokenVerifier(service_issuer=_service_issuer(), user_token_issuer=_user_issuer())

        with pytest.raises(ParamError) as exc:
            await verifier.verify("any-token", audience="admin")

        self.assert_error(exc.value, code=10001, message="未登记的令牌受众")


class TestNormalization(UnitCase):
    """声明归一：脏形态与缺省值。"""

    def test_splits_scope_and_domains(self) -> None:
        """scope / 业务域按空格拆分并丢弃空项。"""
        claims = IdentityClaims(
            subject="svc",
            audience=ConcurrentStableFrozenList(("service",)),
            payload=ConcurrentStableDict(
                {"scope": "user:read  dept:read ", "domains": "user", "tenant_id": "1001", "jti": "j-1"}
            ),
        )

        verified = _from_claims(claims)

        assert list(verified.scopes) == ["user:read", "dept:read"]
        assert list(verified.domains) == ["user"]
        assert (verified.tenant_id, verified.token_id) == ("1001", "j-1")

    def test_non_string_claims_degrade_to_empty(self) -> None:
        """非字符串的 scope / 业务域 / 租户一律归空（令牌 id 按字符串化处理）。"""
        claims = IdentityClaims(
            subject="svc",
            payload=ConcurrentStableDict({"scope": 1, "domains": ["user"], "tenant_id": 1001, "jti": 5}),
        )

        verified = _from_claims(claims)

        assert list(verified.scopes) == []
        assert list(verified.domains) == []
        assert verified.tenant_id is None
        assert verified.token_id == "5"

    def test_verified_token_defaults(self) -> None:
        """归一结果的默认值：空类型 / 空受众 / 空载荷。"""
        verified = VerifiedToken(subject="svc")

        assert (verified.token_type, verified.issuer, verified.service) == ("", "", "")
        assert list(verified.audience) == []
        assert dict(verified.payload) == {}


class TestFactoryAndProvider(UnitCase):
    """工厂与依赖注入：优先本应用装配的实例。"""

    def test_factory_resolves_both_issuers(self) -> None:
        """工厂按配置解析服务令牌与用户令牌签发者并构造校验器。"""
        from bms_core.core.plugin import default_plugin_registry, register_plugin
        from bms_core.oauth.jwt import JwtServiceTokenIssuerFactory
        from bms_core.oauth.user_jwt import JwtUserTokenIssuerFactory

        settings = Settings()
        registry = default_plugin_registry()
        registry.reset()
        try:
            register_plugin("service_token", "jwt", JwtServiceTokenIssuerFactory(settings))
            register_plugin("user_token", "jwt", JwtUserTokenIssuerFactory(settings))
            verifier = UnifiedTokenVerifierFactory(settings).create()
        finally:
            registry.reset()

        assert isinstance(verifier, UnifiedTokenVerifier)
        assert verifier.plugin_name == "unified"

    def test_provider_prefers_assembled_instance(self) -> None:
        """应用状态上有装配实例时直接用它（多服务同进程下避免拿到别家的实例）。"""
        assembled = SimpleNamespace()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(token_verifier=assembled)))

        assert get_token_verifier(cast("Any", request)) is cast("Any", assembled)

    def test_provider_falls_back_to_registry(self) -> None:
        """应用未装配时回落插件注册表解析。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(verify_module, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_token_verifier(cast("Any", request)) is cast("Any", sentinel)
        assert calls.get("args") == (
            "token_verifier",
            settings.token_verifier.provider,
            UnifiedTokenVerifier.contract_version,
        )
