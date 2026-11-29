"""用户双 token 契约（Kiwi 2800）：类型与 kid 前缀 / 签发请求默认值 / 双 token 结果 / 依赖注入。

为什么钉住：`session_id` 同时是 access 与 refresh 的 `jti`——它是「一次登录 = 一个会话」在令牌层的表示，
与 `sys_session`、Redis 会话标记三处对齐；`remember_me` 的缺省必须是 `true`（取 14 天常规有效期），
缺省写反会让所有用户被动变成「关闭浏览器即退出」。`usr-` kid 前缀是公钥端点里区分两类密钥的依据。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.oauth import user_token as user_token_module
from bms_core.oauth.base import TOKEN_TYPE_BEARER
from bms_core.oauth.user_token import (
    DEFAULT_USER_TOKEN_ISSUER,
    USER_TOKEN_KID_PREFIX,
    USER_TOKEN_TYPE_ACCESS,
    USER_TOKEN_TYPE_REFRESH,
    BaseUserTokenIssuer,
    UserTokenPair,
    UserTokenSpec,
    get_user_token_issuer,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2800)


def _request() -> Any:
    """构造带装配配置的请求对象。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestConstants(UnitCase):
    """常量：类型 / kid 前缀 / 默认签发方。"""

    def test_token_types_and_kid_prefix(self) -> None:
        """两类令牌类型区分 access / refresh；用户密钥 kid 带 `usr-` 前缀。"""
        assert (USER_TOKEN_TYPE_ACCESS, USER_TOKEN_TYPE_REFRESH) == ("access", "refresh")
        assert USER_TOKEN_KID_PREFIX == "usr-"

    def test_default_issuer_is_bms(self) -> None:
        """默认签发方 bms（与服务令牌同源标识）。"""
        assert DEFAULT_USER_TOKEN_ISSUER == "bms"

    def test_contract_keys(self) -> None:
        """契约键与注册表键一致。"""
        assert (BaseUserTokenIssuer.key, BaseUserTokenIssuer.plugin_key) == ("user_token", "user_token")


class TestSpecAndPair(UnitCase):
    """签发请求与结果契约。"""

    def test_spec_defaults(self) -> None:
        """缺省「记住我」为真、无租户与 scope（refresh 取常规有效期）。"""
        spec = UserTokenSpec(subject="user-1", session_id="session-1")

        assert spec.remember_me is True
        assert spec.tenant_id is None
        assert list(spec.scopes) == []

    def test_spec_is_frozen(self) -> None:
        """签发请求不可变（签发过程中不得被改写）。"""
        spec = UserTokenSpec(subject="user-1", session_id="session-1")

        with pytest.raises(Exception, match="cannot assign"):
            spec.subject = "other"  # type: ignore[misc]

    def test_pair_defaults_and_payload(self) -> None:
        """结果契约缺省为 Bearer、无有效期与 scope；会话 id 可回显。"""
        pair = UserTokenPair(access_token="a", refresh_token="r", session_id="session-1")

        assert pair.token_type == TOKEN_TYPE_BEARER
        assert (pair.expires_in, pair.refresh_expires_in) == (0, 0)
        assert list(pair.scopes) == []
        assert pair.session_id == "session-1"

    def test_spec_carries_scope_and_tenant(self) -> None:
        """scope 与租户可同时声明（claims 里按需写入）。"""
        spec = UserTokenSpec(
            subject="user-1",
            session_id="session-1",
            tenant_id="1001",
            scopes=ConcurrentStableFrozenList(("api:read",)),
            remember_me=False,
        )

        assert (spec.tenant_id, list(spec.scopes), spec.remember_me) == ("1001", ["api:read"], False)


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_with_contract_version(self) -> None:
        """提供者按配置解析并校验契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(user_token_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_user_token_issuer(_request()) is cast("Any", sentinel)
        assert list(calls) == [("user_token", settings.user_token.provider, BaseUserTokenIssuer.contract_version)]
