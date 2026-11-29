"""身份源契约与协议清单（Kiwi 2782）：协议清单 / 三个数据契约默认值 / 默认拒绝语义 / 依赖注入提供者。

为什么钉住：`IDP_PROTOCOLS` 是行配置校验与注册表分派的共同来源，漏登记一种协议会让该协议的配置写入
静默失效；默认 `verify_token` 是「非 JWT 协议不支持票据校验」的唯一表达，若改成静默返回空声明，CAS /
企微 / 钉钉的票据就会被当成合法身份；`IdentityToken.identity` 是「无令牌、无独立 userinfo 时序」协议
一次取回身份的唯一通路，去掉它这三家的登录链路就断了。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

import bms_core.idp as idp_package
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.idp import base as base_module
from bms_core.idp.base import (
    IDP_PROTOCOLS,
    BaseIdentityProvider,
    IdentityClaims,
    IdentityToken,
    IdentityUser,
    IdpProbeResult,
    get_identity_provider,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2782)


class _MinimalProvider(BaseIdentityProvider):
    """最小身份源实现：只补三个抽象方法，用于验证契约默认语义。"""

    plugin_name: str = "minimal"

    async def authorize(
        self,
        state: str,
        *,
        nonce: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str | None = None,
        service: str | None = None,
    ) -> str:
        del nonce, code_challenge, code_challenge_method, service
        return f"https://minimal-idp/authorize?state={state}"

    async def exchange_token(
        self,
        code: str,
        *,
        code_verifier: str | None = None,
        service: str | None = None,
    ) -> IdentityToken:
        del code_verifier, service
        return IdentityToken(access_token=f"token-{code}")

    async def userinfo(self, access_token: str) -> IdentityUser:
        return IdentityUser(subject="s-1", username="u-1", idp_key=access_token)


def _request() -> Any:
    """构造带装配配置的请求对象（提供者只读 `app.state.settings`）。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestProtocolCatalog(UnitCase):
    """协议清单：四协议同源登记。"""

    def test_package_documents_capability_domain(self) -> None:
        """能力域包入口声明契约 / 实现 / 管理面支撑三部分（导入即覆盖）。"""
        doc = idp_package.__doc__ or ""

        assert "身份源能力域" in doc
        assert "schema.py" in doc and "registry.py" in doc and "ssrf.py" in doc

    def test_protocols_keep_declaration_order(self) -> None:
        """协议清单按 oidc / cas / wecom / dingtalk 顺序登记（分派与用例顺序一致）。"""
        assert list(IDP_PROTOCOLS) == ["oidc", "cas", "wecom", "dingtalk"]

    def test_contract_keys_and_version(self) -> None:
        """契约键 / 注册表键 / 默认契约版本三处一致（装配按此解析插件）。"""
        assert BaseIdentityProvider.key == "identity_provider"
        assert BaseIdentityProvider.plugin_key == "identity_provider"
        assert BaseIdentityProvider.contract_version == DEFAULT_CONTRACT_VERSION


class TestDataContracts(UnitCase):
    """数据契约：缺省值与冻结语义。"""

    def test_token_defaults(self) -> None:
        """令牌只要求 access_token，其余取非敏感缺省（id_token / 身份缺省为空）。"""
        token = IdentityToken(access_token="at-1")

        assert token.token_type == "Bearer"
        assert token.expires_in == 0
        assert token.id_token is None
        assert token.refresh_token is None
        assert token.identity is None

    def test_token_carries_identity_for_cas_style_protocols(self) -> None:
        """无令牌协议经 `identity` 一次回填身份（授权码链路优先消费该字段）。"""
        identity = IdentityUser(subject="cas-user", username="cas-user", idp_key="https://cas.example.com")
        token = IdentityToken(access_token="", identity=identity)

        assert token.access_token == ""
        assert token.identity is identity

    def test_user_and_claims_defaults(self) -> None:
        """用户与声明的可选项缺省为空；来源标识缺省空串（由实现回填）。"""
        user = IdentityUser(subject="s-1", username="u-1")
        claims = IdentityClaims(subject="s-1")

        assert (user.name, user.email, user.tenant, user.idp_key) == (None, None, None, "")
        assert (claims.idp_key, claims.issuer, claims.expires_at, claims.issued_at) == ("", "", 0, 0)
        assert list(claims.audience) == []
        assert dict(claims.payload) == {}

    def test_contracts_are_frozen(self) -> None:
        """三个契约均不可变（验签结果与身份不得被下游改写）。"""
        token = IdentityToken(access_token="at-1")
        user = IdentityUser(subject="s-1", username="u-1")
        claims = IdentityClaims(subject="s-1")

        for target, field in ((token, "access_token"), (user, "subject"), (claims, "subject")):
            with pytest.raises(FrozenInstanceError):
                setattr(target, field, "改写")

    def test_probe_result_defaults(self) -> None:
        """探测结果只要求可达性，诊断字段缺省为空串 / 空状态码。"""
        result = IdpProbeResult(reachable=False)

        assert result.protocol == ""
        assert result.status is None
        assert result.detail == ""


class TestContractDefaults(UnitCase):
    """契约默认实现：不支持即显式拒绝（不静默放行）。"""

    async def test_default_verify_token_rejects_non_jwt_protocol(self) -> None:
        """默认票据校验抛配置错误 40001（CAS / 企微 / 钉钉不承诺 JWT 验签）。"""
        provider = _MinimalProvider()

        with pytest.raises(ConfigError) as exc:
            await provider.verify_token("jwt")

        self.assert_error(exc.value, code=40001, message="不支持 JWT 票据校验")

    async def test_default_probe_is_unreachable(self) -> None:
        """默认探测返回不可达，诊断带协议名（管理面不会把未实现当健康）。"""
        result = await _MinimalProvider().probe()

        assert result.reachable is False
        assert result.protocol == "minimal"
        assert result.detail != ""

    async def test_minimal_provider_still_answers_three_steps(self) -> None:
        """最小实现三步语义可用（授权拿 URL、换码拿令牌、用户信息带来源标识）。"""
        provider = _MinimalProvider()

        assert await provider.authorize("st-1") == "https://minimal-idp/authorize?state=st-1"
        assert (await provider.exchange_token("c-1")).access_token == "token-c-1"
        assert (await provider.userinfo("at-9")).idp_key == "at-9"


class TestProviderResolution(UnitCase):
    """依赖注入提供者：按配置解析并校验契约版本。"""

    def test_resolves_configured_provider_with_contract_version(self) -> None:
        """提供者把配置选定的实现名与契约版本原样交给解析器。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_identity_provider(_request()) is cast("Any", sentinel)
        assert list(calls) == [
            ("identity_provider", settings.identity_provider.provider, BaseIdentityProvider.contract_version)
        ]
