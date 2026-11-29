"""身份源行配置实例化（Kiwi 2787）：密钥引用解析 / 四协议分派 / 实例缓存。

为什么钉住：`sys_identity_provider` 是租户自己配的行，注册表是**行配置 → 可用客户端**的唯一通道。
密钥引用解析一旦容错（缺环境变量时静默用空串），就会带着空密钥去换 code，把「配置漏了」表现成「IdP 拒绝」；
实例缓存键漏掉 `updated_at` 会让改完配置后仍用旧 issuer 发请求，漏掉 `type` 会让同主键改协议后仍走旧实现。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.exceptions import ConfigError, DingtalkConfigError, WecomConfigError
from bms_core.idp.cas import CasIdentityProvider
from bms_core.idp.dingtalk import DingtalkIdentityProvider
from bms_core.idp.oidc import OidcIdentityProvider
from bms_core.idp.registry import IdentityProviderRegistry, IdentityProviderSpec, resolve_secret_ref
from bms_core.idp.wecom import WecomIdentityProvider
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2787)

_ENV_NAME = "BMS_SPEC_SECRET"
"""测试用密钥环境变量名（只在本文件内起落）。"""


def _cfg(**values: object) -> ConcurrentStableDict[str, object]:
    """拼行配置对象（调用方只写关心键）。"""
    return ConcurrentStableDict(values)


def _spec(
    protocol: str,
    config: ConcurrentStableDict[str, object],
    *,
    row_id: int = 7,
    updated_at: str = "2026-11-29T00:00:00Z",
) -> IdentityProviderSpec:
    """拼行配置视图（默认同一行，便于测缓存键）。"""
    return IdentityProviderSpec(
        id=row_id,
        idp_key=f"idp-{protocol}",
        type=protocol,
        config=ConcurrentStableFrozenDict(config),
        updated_at=updated_at,
    )


def _oidc_config(**overrides: object) -> ConcurrentStableDict[str, object]:
    """最小合法 OIDC 行配置。"""
    config = _cfg(
        issuer="https://idp.example.com/realms/bms",
        client_id="bms-client",
        redirect_uri="https://bms.example.com/callback",
        client_secret_ref="env:BMS_SPEC_SECRET",
    )
    for key, value in overrides.items():
        config.set(key, value)
    return config


def _cas_config(**overrides: object) -> ConcurrentStableDict[str, object]:
    """最小合法 CAS 行配置。"""
    config = _cfg(
        cas_server_url="https://cas.example.com/cas",
        redirect_uri="https://bms.example.com/callback",
    )
    for key, value in overrides.items():
        config.set(key, value)
    return config


def _wecom_config(**overrides: object) -> ConcurrentStableDict[str, object]:
    """最小合法企业微信行配置。"""
    config = _cfg(
        corp_id="corp",
        agent_id="agent",
        redirect_uri="https://bms.example.com/callback",
        secret_ref="env:BMS_SPEC_SECRET",
    )
    for key, value in overrides.items():
        config.set(key, value)
    return config


def _dingtalk_config(**overrides: object) -> ConcurrentStableDict[str, object]:
    """最小合法钉钉行配置。"""
    config = _cfg(
        client_id="cid",
        client_secret_ref="env:BMS_SPEC_SECRET",
        redirect_uri="https://bms.example.com/callback",
    )
    for key, value in overrides.items():
        config.set(key, value)
    return config


def _registry() -> IdentityProviderRegistry:
    """构造带固定密钥解析器的注册表（不读进程环境）。"""
    return IdentityProviderRegistry(lambda ref: f"resolved:{ref}", transport=None)


def _failing_registry() -> IdentityProviderRegistry:
    """构造密钥解析失败的注册表（验证专用错误码不串到通用 40001）。"""
    return IdentityProviderRegistry(lambda ref: (_ for _ in ()).throw(ConfigError("解析失败")))


class TestResolveSecretRef(UnitCase):
    """密钥引用解析：只有 `env:` 可用，其余一律拒。"""

    def test_env_reference_reads_environment(self) -> None:
        """`env:变量名` 取环境变量明文（仅运行期内存持有）。"""
        self.monkeypatch.setenv(_ENV_NAME, "s3cr3t")

        assert resolve_secret_ref(f"env:{_ENV_NAME}") == "s3cr3t"

    def test_missing_env_value_is_config_error(self) -> None:
        """环境变量缺失即报错（不得回落空串带着空密钥去换码）。"""
        self.monkeypatch.delenv(_ENV_NAME, raising=False)

        with pytest.raises(ConfigError) as exc:
            resolve_secret_ref(f"env:{_ENV_NAME}")

        self.assert_error(exc.value, code=40001, message="环境变量缺失")

    def test_empty_reference_is_config_error(self) -> None:
        """空引用即报错。"""
        with pytest.raises(ConfigError) as exc:
            resolve_secret_ref("")

        self.assert_error(exc.value, code=40001, message="密钥引用为空")

    def test_secret_prefix_and_unknown_prefix_are_rejected(self) -> None:
        """`secret:` 预留未实现；未知前缀一律拒（零明文入代码）。"""
        with pytest.raises(ConfigError, match="secret: 未实现"):
            resolve_secret_ref("secret:vault/oidc")
        with pytest.raises(ConfigError, match="未知身份源密钥引用前缀"):
            resolve_secret_ref("vault:oidc")


class TestBuild(UnitCase):
    """按协议分派构造：四协议各自必填与错误码。"""

    def test_builds_oidc_client(self) -> None:
        """OIDC 行配置构造出客户端（缺省 scope 补齐三项）。"""
        provider = _registry().build(_spec("oidc", _oidc_config()))

        assert isinstance(provider, OidcIdentityProvider)
        assert cast("Any", provider)._client_id == "bms-client"
        assert cast("Any", provider)._client_secret == "resolved:env:BMS_SPEC_SECRET"
        assert list(cast("Any", provider)._scopes) == ["openid", "profile", "email"]

    def test_oidc_optional_scopes_and_ttls(self) -> None:
        """可选 scope / 缓存 TTL 取行配置值，非法数值回落缺省。"""
        provider = _registry().build(
            _spec("oidc", _oidc_config(scopes=["openid"], discovery_cache_ttl=60, jwks_cache_ttl="bad"))
        )

        assert list(cast("Any", provider)._scopes) == ["openid"]
        assert cast("Any", provider)._discovery_cache_ttl == 60.0
        assert cast("Any", provider)._jwks._ttl == 300.0

    def test_oidc_requires_secret_reference(self) -> None:
        """OIDC 缺 `client_secret_ref` 即拒（不能构造无凭据客户端）。"""
        config = _oidc_config()
        config.get_and_remove("client_secret_ref")

        with pytest.raises(ConfigError) as exc:
            _registry().build(_spec("oidc", config))

        self.assert_error(exc.value, code=40001, message="缺密钥引用 client_secret_ref")

    def test_missing_required_field_is_config_error(self) -> None:
        """必填键缺失即拒（以 issuer 为例）。"""
        config = _oidc_config()
        config.get_and_remove("issuer")

        with pytest.raises(ConfigError) as exc:
            _registry().build(_spec("oidc", config))

        self.assert_error(exc.value, code=40001, message="缺字段 issuer")

    def test_builds_cas_with_default_paths_and_attribute_map(self) -> None:
        """CAS 默认登录 / 校验路径；属性映射覆盖只保留合法字段。"""
        provider = _registry().build(_spec("cas", _cas_config(attribute_map={"username": ["uid"], "unknown": ["x"]})))

        assert isinstance(provider, CasIdentityProvider)
        assert cast("Any", provider)._login_path == "/login"
        assert cast("Any", provider)._service_validate_path == "/p3/serviceValidate"

    def test_cas_attribute_map_override_requires_lists(self) -> None:
        """属性映射值非数组即拒（配置写错不该静默忽略）。"""
        with pytest.raises(ConfigError, match=r"attribute_map\.email 必须是字符串数组"):
            _registry().build(_spec("cas", _cas_config(attribute_map={"email": "mail"})))

    def test_cas_attribute_map_must_be_object(self) -> None:
        """属性映射不是对象即拒（数组 / 字符串都不接受）。"""
        with pytest.raises(ConfigError, match="attribute_map 必须是对象"):
            _registry().build(_spec("cas", _cas_config(attribute_map=["uid"])))

    def test_cas_requires_server_url(self) -> None:
        """CAS 缺服务地址即拒。"""
        with pytest.raises(ConfigError, match="缺字段 cas_server_url"):
            _registry().build(_spec("cas", _cfg(redirect_uri="https://bms.example.com/callback")))

    def test_builds_wecom_and_reports_config_errors(self) -> None:
        """企微构造成功；缺凭据 / mode 非法都转专用错误码 20057。"""
        provider = _registry().build(_spec("wecom", _wecom_config(mode="oauth")))

        assert isinstance(provider, WecomIdentityProvider)
        assert cast("Any", provider)._mode == "oauth"

        with pytest.raises(WecomConfigError) as exc:
            _registry().build(_spec("wecom", _cfg(corp_id="corp", agent_id="agent")))
        self.assert_error(exc.value, code=20057, message="缺字段")

        with pytest.raises(WecomConfigError) as exc:
            _registry().build(_spec("wecom", _wecom_config(mode="sso")))
        self.assert_error(exc.value, code=20057, message="mode 非法")

    def test_wecom_secret_resolution_failure_is_config_error(self) -> None:
        """密钥解析失败同样归企微配置错误（错误码不串到通用 40001）。"""
        with pytest.raises(WecomConfigError) as exc:
            _failing_registry().build(_spec("wecom", _wecom_config()))

        self.assert_error(exc.value, code=20057, message="解析失败")

    def test_builds_dingtalk_and_reports_config_errors(self) -> None:
        """钉钉构造成功；缺凭据 / 密钥解析失败转 20060。"""
        provider = _registry().build(_spec("dingtalk", _dingtalk_config()))

        assert isinstance(provider, DingtalkIdentityProvider)
        assert cast("Any", provider)._client_secret == "resolved:env:BMS_SPEC_SECRET"

        with pytest.raises(DingtalkConfigError) as exc:
            _registry().build(_spec("dingtalk", _cfg(client_id="cid")))
        self.assert_error(exc.value, code=20060, message="缺字段")

        with pytest.raises(DingtalkConfigError) as exc:
            _failing_registry().build(_spec("dingtalk", _dingtalk_config()))
        self.assert_error(exc.value, code=20060, message="解析失败")

    def test_unsupported_type_is_config_error(self) -> None:
        """未支持的协议类型即拒（不静默落到占位实现）。"""
        with pytest.raises(ConfigError) as exc:
            _registry().build(_spec("saml", _cfg()))

        self.assert_error(exc.value, code=40001, message="未支持的 IdP 协议类型")


class TestInstanceCache(UnitCase):
    """实例缓存：`(主键, 更新时间, 协议)` 三要素。"""

    def test_same_spec_reuses_instance(self) -> None:
        """同一行同一版本复用实例（保留实例内的 Discovery / JWKS 缓存）。"""
        registry = _registry()
        spec = _spec("oidc", _oidc_config())

        assert registry.get(spec) is registry.get(spec)

    def test_config_change_rebuilds_instance(self) -> None:
        """行更新时间变化即重建（配置改了必须换客户端）。"""
        registry = _registry()
        first = registry.get(_spec("oidc", _oidc_config()))

        second = registry.get(_spec("oidc", _oidc_config(), updated_at="2026-11-29T01:00:00Z"))

        assert second is not first
        assert cast("Any", second)._issuer == "https://idp.example.com/realms/bms"

    def test_type_or_id_change_rebuilds_instance(self) -> None:
        """协议或主键变化即重建（同主键换协议不得复用旧实现）。"""
        registry = _registry()
        oidc = registry.get(_spec("oidc", _oidc_config()))
        cas = registry.get(_spec("cas", _cas_config()))
        other_row = registry.get(_spec("oidc", _oidc_config(), row_id=8))

        assert not isinstance(cas, OidcIdentityProvider)
        assert other_row is not oidc

    def test_clear_drops_all_cached_instances(self) -> None:
        """`clear()` 后重新构造（测试与调试用）。"""
        registry = _registry()
        spec = _spec("oidc", _oidc_config())
        first = registry.get(spec)

        registry.clear()

        assert registry.get(spec) is not first

    def test_build_does_not_cache(self) -> None:
        """`build()` 直接构造（每次新实例，供一次性使用）。"""
        registry = _registry()
        spec = _spec("oidc", _oidc_config())

        assert registry.build(spec) is not registry.build(spec)
