"""服务令牌契约（Kiwi 2796）：双类受众 / 类型与业务域声明 / 签发请求默认值 / 依赖注入。

为什么钉住：`aud` 是双类 JWT 的隔离线——用户令牌 `aud=api` 与服务令牌 `aud=service` 一旦写反，用户票据
就能当服务身份调东向接口（或反之）；`domains` 声明是服务令牌新增的能力域约束（07C），键名与分隔符写错
会让入站侧「域归属」判定恒假、所有服务间调用被拒。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.oauth import token as token_module
from bms_core.oauth.token import (
    DEFAULT_SERVICE_TOKEN_ISSUER,
    DEFAULT_SERVICE_TOKEN_TTL,
    SERVICE_DOMAIN_CLAIM,
    SERVICE_DOMAIN_SEPARATOR,
    SERVICE_TOKEN_TYPE,
    TOKEN_AUDIENCE_API,
    TOKEN_AUDIENCE_SERVICE,
    BaseServiceTokenIssuer,
    ServiceTokenSpec,
    get_service_token_issuer,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2796)


def _request() -> Any:
    """构造带装配配置的请求对象。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestConstants(UnitCase):
    """常量：受众 / 类型 / 域声明 / 默认值。"""

    def test_audiences_are_distinct(self) -> None:
        """两类受众互不相同（双类 JWT 的隔离线）。"""
        assert TOKEN_AUDIENCE_API == "api"
        assert TOKEN_AUDIENCE_SERVICE == "service"
        assert TOKEN_AUDIENCE_API != TOKEN_AUDIENCE_SERVICE

    def test_service_type_and_domain_claim(self) -> None:
        """服务 JWT 的类型值与业务域声明键、分隔符（与 `scope` 同口径用空格）。"""
        assert SERVICE_TOKEN_TYPE == "service"
        assert SERVICE_DOMAIN_CLAIM == "domains"
        assert SERVICE_DOMAIN_SEPARATOR == " "

    def test_default_issuer_and_ttl(self) -> None:
        """默认签发方 bms、默认有效期 300 秒（短时令牌）。"""
        assert DEFAULT_SERVICE_TOKEN_ISSUER == "bms"
        assert DEFAULT_SERVICE_TOKEN_TTL == 300

    def test_contract_key_and_version(self) -> None:
        """契约键与注册表键一致（装配按 `service_token` 解析）。"""
        assert (BaseServiceTokenIssuer.key, BaseServiceTokenIssuer.plugin_key) == ("service_token", "service_token")


class TestSpec(UnitCase):
    """签发请求：可选项缺省即「不写该声明」。"""

    def test_optional_fields_default_empty(self) -> None:
        """scope / 业务域缺省为空集、租户与 TTL 缺省 None（由实现取默认）。"""
        spec = ServiceTokenSpec(service="platform")

        assert list(spec.scopes) == []
        assert list(spec.domains) == []
        assert spec.tenant_id is None
        assert spec.ttl is None

    def test_spec_is_frozen(self) -> None:
        """签发请求不可变（签发过程中不得被改写）。"""
        spec = ServiceTokenSpec(service="platform")

        with pytest.raises(FrozenInstanceError):
            spec.service = "other"  # type: ignore[misc]

    def test_spec_carries_scope_and_domains(self) -> None:
        """scope 与业务域可同时声明（入站侧据此判能力域归属）。"""
        spec = ServiceTokenSpec(
            service="platform",
            scopes=ConcurrentStableFrozenList(("user:read",)),
            domains=ConcurrentStableFrozenList(("user", "dept")),
            tenant_id="1001",
            ttl=60,
        )

        assert (list(spec.scopes), list(spec.domains), spec.tenant_id, spec.ttl) == (
            ["user:read"],
            ["user", "dept"],
            "1001",
            60,
        )


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_with_contract_version(self) -> None:
        """提供者按配置解析并校验契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(token_module, "resolve_plugin", _resolve)
        settings = Settings()

        assert get_service_token_issuer(_request()) is cast("Any", sentinel)
        assert list(calls) == [
            ("service_token", settings.service_token.provider, BaseServiceTokenIssuer.contract_version)
        ]
