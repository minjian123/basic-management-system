"""开放接口契约（Kiwi 2793）：授权类型 / 令牌类型 / 客户端凭证脱敏 / 两个依赖注入提供者。

为什么钉住：开放接口是唯一对外签令牌的面。`ClientCredentials` 的 `repr` 必须脱敏——日志里打一行凭证对象
就等于把第三方密钥写进日志；`GRANT_TYPES` 是「本平台支持哪些授权方式」的登记源，多登记一种就是多一条
未实现却被声称支持的路径；scope 校验契约与权限码契约分工（先 scope 后权限码）不能混。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

import bms_core.oauth as oauth_package
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.oauth import base as base_module
from bms_core.oauth.base import (
    GRANT_TYPES,
    NULL_ACCESS_TOKEN,
    TOKEN_TYPE_BEARER,
    BaseOAuthServer,
    BaseScopeChecker,
    ClientCredentials,
    OAuthToken,
    get_oauth_server,
    get_scope_checker,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2793)


def _request() -> Any:
    """构造带装配配置的请求对象（提供者只读 `app.state.settings`）。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestConstants(UnitCase):
    """常量登记：授权类型 / 令牌类型 / 占位令牌。"""

    def test_grant_types_are_declared_in_order(self) -> None:
        """三种授权类型按「客户端凭证 → 授权码 → 刷新」登记。"""
        assert list(GRANT_TYPES) == ["client_credentials", "authorization_code", "refresh_token"]

    def test_token_type_and_null_token(self) -> None:
        """令牌类型为 Bearer；占位令牌是固定可断言字符串（便于调用链贯穿）。"""
        assert TOKEN_TYPE_BEARER == "Bearer"
        assert NULL_ACCESS_TOKEN == "null-access-token"

    def test_package_documents_domain_split(self) -> None:
        """域入口声明「服务端签发 / scope 校验 / 服务 JWT / 用户双 token」四块分工。"""
        doc = oauth_package.__doc__ or ""

        assert "开放接口能力域" in doc and "token.py" in doc and "user_token.py" in doc


class TestContracts(UnitCase):
    """数据契约：默认值与密钥脱敏。"""

    def test_client_credentials_defaults_and_masked_repr(self) -> None:
        """凭证默认无 scope / 无租户 / 版本 0 / TTL 0；`repr` 不得出现密钥明文（入日志即泄密）。"""
        credentials = ClientCredentials(client_id="app-1", client_secret="s3cr3t-value")

        assert list(credentials.scopes) == []
        assert (credentials.tenant_id, credentials.token_version, credentials.ttl_seconds) == ("", 0, 0)
        assert "s3cr3t-value" not in repr(credentials)
        assert "app-1" in repr(credentials)

    def test_base_oauth_server_verify_defaults_fail_closed(self) -> None:
        """`BaseOAuthServer.verify` 默认 fail-closed（未选真实实现一律 `AuthError`）。"""
        from bms_core.core.exceptions import AuthError
        from bms_core.oauth.base import OpenAccessClaims
        from bms_core.oauth.null import NullOAuthServer

        assert "OpenAccessClaims" in base_module.__all__
        with pytest.raises(AuthError) as exc:
            BaseOAuthServer.verify(cast("Any", NullOAuthServer()), "any-token")
        assert exc.value.code == 20001
        assert OpenAccessClaims(subject="s").token_type == ""

    def test_oauth_token_defaults(self) -> None:
        """令牌响应缺省为 Bearer、无有效期、无 scope。"""
        token = OAuthToken(access_token="at-1")

        assert (token.token_type, token.expires_in, list(token.scopes)) == (TOKEN_TYPE_BEARER, 0, [])

    def test_abstract_contracts_cannot_be_instantiated(self) -> None:
        """两个能力契约都是抽象基类（子类必须补签发 / 校验实现）。"""
        with pytest.raises(TypeError):
            BaseOAuthServer()  # type: ignore[abstract]
        with pytest.raises(TypeError):
            BaseScopeChecker()  # type: ignore[abstract]

    def test_contract_keys_and_versions(self) -> None:
        """两个契约的注册表键与默认契约版本（装配按此解析）。"""
        assert (BaseOAuthServer.key, BaseOAuthServer.plugin_key) == ("oauth_server", "oauth_server")
        assert (BaseScopeChecker.key, BaseScopeChecker.plugin_key) == ("scope_checker", "scope_checker")
        assert BaseOAuthServer.contract_version == BaseScopeChecker.contract_version


class TestProviders(UnitCase):
    """依赖注入提供者：按配置解析并校验契约版本。"""

    def test_both_providers_resolve(self) -> None:
        """两个提供者把配置选定的实现名与契约版本交给解析器。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_oauth_server(_request()) is cast("Any", sentinel)
        assert get_scope_checker(_request()) is cast("Any", sentinel)
        assert list(calls) == [
            ("oauth_server", settings.oauth_server.provider, BaseOAuthServer.contract_version),
            ("scope_checker", settings.scope_checker.provider, BaseScopeChecker.contract_version),
        ]
