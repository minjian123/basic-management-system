"""IdP 行实例化桥接：配置 JSON 解析 / 回调地址派生 / 实例缓存与失效。

它是「数据库行」与「基座实例注册表」之间唯一的桥：配置解析失败必须转 40001（不是 500），
回调地址必须「行配置优先、缺省按基址派生」——两处口径错一次，授权跳转就全错。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from bms_core.core.exceptions import ConfigError
from bms_core.idp.registry import IdentityProviderRegistry
from bms_core.models.identity.identity_provider import SysIdentityProvider
from bms_identity.domains.identity_federation.services.provider_registry import ProviderRegistry
from tests_support.identity import default_idp_config, mock_idp_transport
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3484)

_BASE = "https://gw.test"


def _row(
    *,
    config: str,
    idp_key: str = "corp-oidc",
    protocol: str = "oidc",
    updated_at: object = None,
    row_id: int = 7,
) -> SysIdentityProvider:
    """造一个未落库的 IdP 行（桥接是纯函数，不需要库）。

    Args:
        config: `config` 列原文。
        idp_key: 租户内标识。
        protocol: 协议类型。
        updated_at: 更新时间（None / datetime / 字符串三态）。
        row_id: 主键。

    Returns:
        SysIdentityProvider: 行对象。
    """
    return SysIdentityProvider(
        id=row_id,
        form_key="identity_provider",
        name="测试身份源",
        idp_key=idp_key,
        type=protocol,
        config=config,
        status="enabled",
        sort=0,
        updated_at=updated_at,
    )


def _registry(*, callback_base_url: str = "") -> Any:
    """构造注入了 MockTransport 的桥接。

    Args:
        callback_base_url: 回调地址基址（空串 = 不派生）。

    Returns:
        tuple[ProviderRegistry, list[httpx.Request]]: 桥接与出站请求记录。
    """
    transport, recorded = mock_idp_transport()
    inner = IdentityProviderRegistry(lambda _ref: "case-secret", transport=transport)
    return ProviderRegistry(registry=inner, callback_base_url=callback_base_url), recorded


class TestRedirectUri(ServiceUnitCase):
    """行生效回调地址。"""

    async def test_row_config_wins(self) -> None:
        """行配置里的 `redirect_uri` 原样生效（网关形态覆盖）。"""
        registry, _ = _registry(callback_base_url=_BASE)
        row = _row(config='{"redirect_uri": "https://row.test/cb"}')

        assert registry.redirect_uri_for(row) == "https://row.test/cb"

    async def test_derived_from_base_url(self) -> None:
        """缺省按回调基址派生 `{base}/api/v1/auth/sso/{idp_key}/callback`。"""
        registry, _ = _registry(callback_base_url=_BASE)
        row = _row(config="{}")

        assert registry.redirect_uri_for(row) == f"{_BASE}/api/v1/auth/sso/corp-oidc/callback"

    async def test_base_url_trailing_slash_stripped(self) -> None:
        """基址尾斜杠在构造期去掉（防双斜杠）。"""
        registry, _ = _registry(callback_base_url="https://gw.test/")

        assert registry.redirect_uri_for(_row(config="{}")) == f"{_BASE}/api/v1/auth/sso/corp-oidc/callback"

    async def test_both_missing_returns_empty(self) -> None:
        """行配置与基址都缺 → 空串（授权跳转侧按缺配置处理）。"""
        registry, _ = _registry()

        assert registry.redirect_uri_for(_row(config="{}")) == ""

    async def test_blank_row_value_falls_back(self) -> None:
        """行配置为空白串视同未配置。"""
        registry, _ = _registry(callback_base_url=_BASE)

        assert (
            registry.redirect_uri_for(_row(config='{"redirect_uri": "   "}'))
            == f"{_BASE}/api/v1/auth/sso/corp-oidc/callback"
        )


class TestSpecFor(ServiceUnitCase):
    """行 → 实例规格。"""

    async def test_derives_and_injects_redirect(self) -> None:
        """派生出的回调地址写进规格的配置里（实例构造只认规格）。"""
        registry, _ = _registry(callback_base_url=_BASE)

        spec = registry.spec_for(_row(config='{"issuer": "https://idp.test"}'))

        assert spec.id == 7
        assert spec.idp_key == "corp-oidc"
        assert spec.type == "oidc"
        assert spec.config["issuer"] == "https://idp.test"
        assert spec.config["redirect_uri"] == f"{_BASE}/api/v1/auth/sso/corp-oidc/callback"

    async def test_row_redirect_not_overridden(self) -> None:
        """行配置已有回调地址时不被基址覆盖。"""
        registry, _ = _registry(callback_base_url=_BASE)

        spec = registry.spec_for(_row(config='{"redirect_uri": "https://row.test/cb"}'))

        assert spec.config["redirect_uri"] == "https://row.test/cb"

    async def test_updated_at_normalized(self) -> None:
        """`datetime` 规范化为 ISO 字符串（实例缓存键组成）。"""
        registry, _ = _registry()

        spec = registry.spec_for(_row(config="{}", updated_at=datetime(2026, 1, 2, 3, 4, 5)))

        assert spec.updated_at == "2026-01-02T03:04:05"

    async def test_updated_at_string_passthrough(self) -> None:
        """字符串原样保留（历史行可能已是文本）。"""
        registry, _ = _registry()

        assert registry.spec_for(_row(config="{}", updated_at="2026-01-02")).updated_at == "2026-01-02"

    async def test_updated_at_missing_is_empty(self) -> None:
        """未落库行无更新时间 → 空串。"""
        registry, _ = _registry()

        assert registry.spec_for(_row(config="{}")).updated_at == ""

    @pytest.mark.parametrize("raw", ["{not-json", "[1, 2]", '"text"'])
    async def test_invalid_config_raises_config_error(self, raw: str) -> None:
        """非法 JSON / 非对象一律 40001（不静默回落空配置）。"""
        registry, _ = _registry()

        with pytest.raises(ConfigError) as exc:
            registry.spec_for(_row(config=raw))

        self.assert_error(exc.value, code=40001)

    async def test_null_config_treated_as_empty_object(self) -> None:
        """`config` 为空列按 `{}` 处理。"""
        registry, _ = _registry()

        assert dict(registry.spec_for(_row(config="")).config) == {}


class TestSpecForConfig(ServiceUnitCase):
    """草稿配置 → 规格（不落库、不缓存）。"""

    async def test_zero_id_and_empty_updated_at(self) -> None:
        """草稿规格的主键 0、更新时间空串（不参与实例缓存键）。"""
        registry, _ = _registry()

        spec = registry.spec_for_config(idp_key="draft", type="cas", config=default_idp_config("cas"))

        assert spec.id == 0
        assert spec.updated_at == ""
        assert spec.type == "cas"

    async def test_keeps_given_redirect(self) -> None:
        """草稿里已给的 `redirect_uri` 不被覆盖。"""
        registry, _ = _registry(callback_base_url=_BASE)
        config = default_idp_config("oidc", redirect_uri="https://draft.test/cb")

        spec = registry.spec_for_config(idp_key="draft", type="oidc", config=config)

        assert spec.config["redirect_uri"] == "https://draft.test/cb"

    async def test_does_not_mutate_input(self) -> None:
        """补 `redirect_uri` 用新映射，不改调用方传入的对象。"""
        registry, _ = _registry(callback_base_url=_BASE)
        config = default_idp_config("oidc")

        registry.spec_for_config(idp_key="draft", type="oidc", config=config)

        assert "redirect_uri" not in config


class TestInstanceCache(ServiceUnitCase):
    """实例按 `(id, updated_at, type)` 缓存。"""

    async def test_same_spec_returns_same_instance(self) -> None:
        """同规格两次取实例是同一对象（逐请求不重建）。"""
        registry, _ = _registry(callback_base_url=_BASE)
        row = _row(config='{"cas_server_url": "https://cas.test/cas"}', protocol="cas")

        first = registry.instance_for(row)
        second = registry.instance_for(row)

        assert first is second

    async def test_changed_updated_at_rebuilds(self) -> None:
        """行更新时间变化 → 缓存失效、重建实例。"""
        registry, _ = _registry(callback_base_url=_BASE)
        config = '{"cas_server_url": "https://cas.test/cas"}'

        first = registry.instance_for(_row(config=config, protocol="cas", updated_at="2026-01-01"))
        second = registry.instance_for(_row(config=config, protocol="cas", updated_at="2026-01-02"))

        assert first is not second

    async def test_clear_forces_rebuild(self) -> None:
        """`clear()` 清空缓存（测试 / 调试出口）。"""
        registry, _ = _registry(callback_base_url=_BASE)
        row = _row(config='{"cas_server_url": "https://cas.test/cas"}', protocol="cas")
        first = registry.instance_for(row)

        registry.clear()

        assert registry.instance_for(row) is not first

    async def test_instance_for_spec_matches_registry(self) -> None:
        """按规格取实例与按行取实例同源（同一注册表缓存）。"""
        registry, _ = _registry(callback_base_url=_BASE)
        row = _row(config='{"cas_server_url": "https://cas.test/cas"}', protocol="cas")

        spec = registry.spec_for(row)

        assert registry.instance_for_spec(spec) is registry.instance_for(row)

    async def test_unbuildable_spec_raises_config_error(self) -> None:
        """必填缺失（cas 无 `redirect_uri` 且无基址）→ 40001。"""
        registry, _ = _registry()
        row = _row(config='{"cas_server_url": "https://cas.test/cas"}', protocol="cas")

        with pytest.raises(ConfigError):
            registry.instance_for(row)
