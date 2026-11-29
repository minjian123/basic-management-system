"""身份源行配置校验与脱敏（Kiwi 2784）：键白名单 / 九类值规格 / 密钥引用 / 响应层脱敏。

为什么钉住：`sys_identity_provider.config` 是租户可写、运行期被注册表直接消费的 JSON。四件事一旦松动就出事：
未知键不拒会让脏配置长期潜伏（改名后无人发现）、密钥允许明文会让凭据进库、出站地址不校验等于把 SSRF
开在管理面、响应不脱敏等于把 `env:` 引用与历史明文一并回吐给前端。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import IdpConfigInvalidError
from bms_core.idp.schema import has_secret, mask_provider_config, validate_provider_config
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2784)


def _config(**values: object) -> ConcurrentStableDict[str, object]:
    """拼行配置（调用方只写关心键）。"""
    return ConcurrentStableDict(values)


def _oidc(**overrides: object) -> ConcurrentStableDict[str, object]:
    """拼一份最小合法 OIDC 配置，按需覆盖。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "issuer": "https://idp.example.com/realms/bms",
            "client_id": "bms-client",
            "client_secret_ref": "env:BMS_OIDC_SECRET",
        }
    )
    for key, value in overrides.items():
        base.set(key, value)
    return base


class TestProtocolAndKeys(UnitCase):
    """协议与键白名单：只认登记过的协议与键。"""

    def test_rejects_unknown_protocol(self) -> None:
        """未登记的协议直接拒（不允许新增协议绕过声明式校验）。"""
        with pytest.raises(IdpConfigInvalidError) as exc:
            validate_provider_config("saml", _config(), allow_private_hosts=False)

        self.assert_error(exc.value, code=20064, message="不支持的 IdP 协议类型")

    def test_rejects_unknown_key(self) -> None:
        """未知键拒（防手写脏键长期潜伏）。"""
        with pytest.raises(IdpConfigInvalidError) as exc:
            validate_provider_config("oidc", _oidc(typo_client="x"), allow_private_hosts=False)

        self.assert_error(exc.value, code=20064, message="含未知键：typo_client")

    def test_requires_protocol_mandatory_keys(self) -> None:
        """四协议各自必填键缺失即拒（OIDC 缺 issuer / CAS 缺服务地址 / 企微与钉钉缺凭据）。"""
        for protocol, config in (
            ("oidc", _config(client_id="c", client_secret_ref="env:S")),
            ("cas", _config()),
            ("wecom", _config(corp_id="corp", agent_id="agent")),
            ("dingtalk", _config(client_id="c")),
        ):
            with pytest.raises(IdpConfigInvalidError) as exc:
                validate_provider_config(protocol, config, allow_private_hosts=False)
            self.assert_error(exc.value, code=20064, message="缺必填字段")

    def test_accepts_minimal_configs_for_all_protocols(self) -> None:
        """四协议最小合法配置均通过（归一化后仍是对象）。"""
        cases = (
            ("oidc", _oidc()),
            ("cas", _config(cas_server_url="https://cas.example.com/cas")),
            ("wecom", _config(corp_id="corp", agent_id="agent", secret_ref="env:WECOM")),
            ("dingtalk", _config(client_id="cid", client_secret_ref="env:DING")),
        )

        for protocol, config in cases:
            normalized = validate_provider_config(protocol, config, allow_private_hosts=False)
            assert dict(normalized) == dict(config), protocol


class TestValueKinds(UnitCase):
    """九类值规格：逐类校验并归一化。"""

    def test_string_value_is_trimmed_and_non_empty(self) -> None:
        """字符串去空白；空串 / 非字符串拒。"""
        normalized = validate_provider_config("oidc", _oidc(client_id="  bms-client  "), allow_private_hosts=False)
        assert normalized.get("client_id") == "bms-client"
        for bad in ("", "   ", 12):
            with pytest.raises(IdpConfigInvalidError, match="必须是非空字符串"):
                validate_provider_config("oidc", _oidc(client_id=bad), allow_private_hosts=False)

    def test_bool_value_rejects_non_bool(self) -> None:
        """布尔键只接受真布尔（`"true"` 字符串不当真值）。"""
        normalized = validate_provider_config("oidc", _oidc(jit_enabled=True), allow_private_hosts=False)
        assert normalized.get("jit_enabled") is True
        with pytest.raises(IdpConfigInvalidError, match="必须是布尔值"):
            validate_provider_config("oidc", _oidc(jit_enabled="true"), allow_private_hosts=False)

    def test_number_value_rejects_bool_and_text(self) -> None:
        """数值键拒布尔（Python 里 `True` 是 int）与文本。"""
        normalized = validate_provider_config("oidc", _oidc(discovery_cache_ttl=60), allow_private_hosts=False)
        assert normalized.get("discovery_cache_ttl") == 60
        normalized = validate_provider_config("oidc", _oidc(jwks_cache_ttl=12.5), allow_private_hosts=False)
        assert normalized.get("jwks_cache_ttl") == 12.5
        for bad in (True, "60"):
            with pytest.raises(IdpConfigInvalidError, match="必须是数值"):
                validate_provider_config("oidc", _oidc(discovery_cache_ttl=bad), allow_private_hosts=False)

    def test_enum_value_limited_to_declared_options(self) -> None:
        """枚举键限定取值（企微 `mode` 只有 qr / oauth）。"""
        config = _config(corp_id="corp", agent_id="agent", secret_ref="env:W", mode="oauth")
        assert validate_provider_config("wecom", config, allow_private_hosts=False).get("mode") == "oauth"
        bad = _config(corp_id="corp", agent_id="agent", secret_ref="env:W", mode="sso")
        with pytest.raises(IdpConfigInvalidError, match="取值非法"):
            validate_provider_config("wecom", bad, allow_private_hosts=False)

    def test_string_list_dedupes_and_rejects_bad_items(self) -> None:
        """字符串数组去空白去重；非数组 / 含空元素 / 含非字符串拒。"""
        normalized = validate_provider_config(
            "oidc",
            _oidc(allowed_email_domains=[" example.com ", "example.com", "corp.cn"]),
            allow_private_hosts=False,
        )
        assert list(cast("Any", normalized.get("allowed_email_domains"))) == ["example.com", "corp.cn"]
        for bad in ("example.com", ["ok", ""], ["ok", 3]):
            with pytest.raises(IdpConfigInvalidError, match=r"字符串数组|含非法元素"):
                validate_provider_config("oidc", _oidc(allowed_email_domains=bad), allow_private_hosts=False)

    def test_string_map_requires_object_of_lists(self) -> None:
        """CAS 属性映射：值必须是字符串数组（嵌套值同样走数组规格）。"""
        config = _config(
            cas_server_url="https://cas.example.com/cas",
            attribute_map={"username": ["uid"], "email": "mail"},
        )
        with pytest.raises(IdpConfigInvalidError, match=r"attribute_map\.email"):
            validate_provider_config("cas", config, allow_private_hosts=False)
        ok = _config(cas_server_url="https://cas.example.com/cas", attribute_map={"username": ["uid", "account"]})
        normalized = validate_provider_config("cas", ok, allow_private_hosts=False)
        assert list(cast("Any", normalized.get("attribute_map"))["username"]) == ["uid", "account"]
        with pytest.raises(IdpConfigInvalidError, match="必须是对象"):
            validate_provider_config(
                "cas",
                _config(cas_server_url="https://cas.example.com/cas", attribute_map=[]),
                allow_private_hosts=False,
            )


class TestSecretAndUrlKinds(UnitCase):
    """密钥引用与两类地址规格。"""

    def test_secret_ref_only_accepts_env_reference(self) -> None:
        """密钥只接受 `env:变量名`；明文与 `secret:` 预留形态都拒。"""
        with pytest.raises(IdpConfigInvalidError, match="只接受 env:变量名"):
            validate_provider_config("oidc", _oidc(client_secret_ref="plain-secret"), allow_private_hosts=False)
        with pytest.raises(IdpConfigInvalidError, match="secret: 引用未实现"):
            validate_provider_config("oidc", _oidc(client_secret_ref="secret:vault/x"), allow_private_hosts=False)
        with pytest.raises(IdpConfigInvalidError, match="必须是非空字符串"):
            validate_provider_config("oidc", _oidc(client_secret_ref=""), allow_private_hosts=False)

    def test_secret_ref_rejects_bad_env_name(self) -> None:
        """`env:` 后的变量名须合法（数字开头 / 含连字符都拒）。"""
        for bad in ("env:", "env:1ABC", "env:A-B"):
            with pytest.raises(IdpConfigInvalidError, match="只接受 env:变量名"):
                validate_provider_config("oidc", _oidc(client_secret_ref=bad), allow_private_hosts=False)

    def test_outbound_url_rejects_private_host_when_not_allowed(self) -> None:
        """出站地址按 SSRF 口径拦内网（默认关闭豁免）。"""
        with pytest.raises(IdpConfigInvalidError, match="禁止内网 / 保留地址"):
            validate_provider_config("oidc", _oidc(issuer="http://10.0.0.9/realms/bms"), allow_private_hosts=False)
        allowed = validate_provider_config("oidc", _oidc(issuer="http://10.0.0.9/realms/bms"), allow_private_hosts=True)
        assert allowed.get("issuer") == "http://10.0.0.9/realms/bms"

    def test_client_url_keeps_internal_host(self) -> None:
        """跳转地址不做内网校验（本地开发回调合法），只校验协议。"""
        normalized = validate_provider_config(
            "oidc",
            _oidc(redirect_uri="http://127.0.0.1:8080/callback"),
            allow_private_hosts=False,
        )
        assert normalized.get("redirect_uri") == "http://127.0.0.1:8080/callback"
        with pytest.raises(IdpConfigInvalidError, match="协议不受支持"):
            validate_provider_config("oidc", _oidc(redirect_uri="ftp://x/cb"), allow_private_hosts=False)


class TestMasking(UnitCase):
    """响应层脱敏：敏感键只回前缀。"""

    def test_masks_declared_secret_keys(self) -> None:
        """声明的密钥键值替换为「前缀 + ***」，其余键原样。"""
        masked = mask_provider_config(
            "oidc",
            _oidc(issuer="https://idp.example.com", client_secret_ref="env:BMS_OIDC_SECRET"),
        )

        assert masked.get("client_secret_ref") == "env:***"
        assert masked.get("issuer") == "https://idp.example.com"

    def test_masks_unknown_secret_shaped_keys(self) -> None:
        """历史脏配置里的疑似密钥键（`_ref` 结尾 / 含 secret）也脱敏。"""
        config = _config(legacy_token_ref="env:LEGACY", raw_secret="plain", note="x")

        masked = mask_provider_config("oidc", config)

        assert masked.get("legacy_token_ref") == "env:***"
        assert masked.get("raw_secret") == "***"
        assert masked.get("note") == "x"

    def test_mask_falls_back_to_stars_for_odd_values(self) -> None:
        """非引用形态 / 未知前缀一律 `***`（不泄露原值）。"""
        assert mask_provider_config("oidc", _config(client_secret_ref="plain"))["client_secret_ref"] == "***"
        assert mask_provider_config("oidc", _config(client_secret_ref="vault:***"))["client_secret_ref"] == "***"
        assert mask_provider_config("oidc", _config(client_secret_ref=123))["client_secret_ref"] == "***"

    def test_unknown_protocol_returns_empty_mapping(self) -> None:
        """未登记协议不做脱敏推断，直接回空对象（不原样回吐）。"""
        assert dict(mask_provider_config("saml", _oidc())) == {}

    def test_has_secret_reports_configured_credentials(self) -> None:
        """密钥已填写判定：只认声明的密钥键且值非空。"""
        assert has_secret("oidc", _oidc()) is True
        assert has_secret("oidc", _oidc(client_secret_ref="   ")) is False
        assert has_secret("oidc", _config(issuer="https://idp.example.com", client_id="c")) is False
        assert has_secret("saml", _oidc()) is False
