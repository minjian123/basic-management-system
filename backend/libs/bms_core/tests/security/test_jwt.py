"""JWT 令牌编解码（Kiwi 2857）。

为什么钉住：令牌编解码是「谁在访问」的唯一凭据出口。签发选错密钥 → 轮换期签出验不过的令牌；验签只认
一把公钥 → 轮换窗口内在途令牌整批 401；`exp` 校验漏掉「非数值」形态 → 伪造声明可绕过有效期；容差写反
→ 刚过期的令牌仍放行。这些都在真实网关与多实例下才会暴露，故在单元层一次钉死。
"""

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
# pyright: reportPrivateUsage=false

from __future__ import annotations

import base64
import json
import time
from typing import cast

import pytest
from joserfc import jwt
from joserfc.jwk import ECKey, RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError
from bms_core.idp.jwks import DEFAULT_ALGORITHMS, DEFAULT_LEEWAY
from bms_core.oauth.keys import TokenKey
from bms_core.security.jwt import JwtTokenCodec, JwtTokenCodecFactory
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2857)


def _rsa_key(kid: str, *, with_private: bool = True) -> TokenKey:
    """构造 RSA 密钥（同算法复用同一对密钥，避免逐例生成 2048 位）。

    Args:
        kid: 密钥标识。
        with_private: 是否带私钥（False 表示只发布公钥）。

    Returns:
        TokenKey: 密钥。
    """
    private_pem, public_pem = pem_pair("RS256")
    return TokenKey(kid=kid, algorithm="RS256", public_key=public_pem, private_key=private_pem if with_private else "")


def _ec_key(kid: str) -> TokenKey:
    """构造独立的 EC 密钥（每调用一份新材料，供密钥轮换用例）。

    Args:
        kid: 密钥标识。

    Returns:
        TokenKey: 密钥。
    """
    key = ECKey.generate_key("P-256")
    return TokenKey(
        kid=kid,
        algorithm="ES256",
        public_key=key.as_pem(private=False).decode("ascii"),
        private_key=key.as_pem(private=True).decode("ascii"),
    )


def _codec(*kids: str, active_kid: str = "", leeway: int = DEFAULT_LEEWAY) -> JwtTokenCodec:
    """构造编解码实例（缺省一把 RSA 密钥）。

    Args:
        *kids: 密钥标识（空则用 `usr-a`）。
        active_kid: 当前签名密钥。
        leeway: 过期容差（秒）。

    Returns:
        JwtTokenCodec: 编解码实例。
    """
    effective = kids or ("usr-a",)
    return JwtTokenCodec(keys=[_rsa_key(kid) for kid in effective], active_kid=active_kid, leeway=leeway)


def _claims(**extra: object) -> ConcurrentStableDict[str, object]:
    """构造声明。

    Args:
        **extra: 覆盖字段。

    Returns:
        ConcurrentStableDict[str, object]: 声明。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"sub": "user-1", "aud": "api"})
    for key, value in extra.items():
        payload.set(key, value)
    return payload


def _header(token: str) -> ConcurrentStableDict[str, object]:
    """解出 JWT 头（只看算法与 kid，不验签）。

    Args:
        token: 紧凑串。

    Returns:
        ConcurrentStableDict[str, object]: 头部声明。
    """
    part = token.split(".", 1)[0]
    padding = "=" * (-len(part) % 4)
    return ConcurrentStableDict(json.loads(base64.urlsafe_b64decode(part + padding)))


class TestIssue(UnitCase):
    """签发：自动补 iat / 按需补 exp / 不覆盖调用方声明。"""

    def test_adds_iat_and_exp(self) -> None:
        """`encode` 自动补 `iat`，给了有效期即补 `exp`。"""
        codec = _codec()
        before = int(time.time())

        claims = codec.decode(codec.encode(_claims(), expires_in=60))

        assert claims.get("sub") == "user-1"
        assert claims.get("aud") == "api"
        assert int(cast("int", claims.get("iat"))) >= before
        assert int(cast("int", claims.get("exp"))) >= before + 60

    def test_omits_exp_without_expires_in(self) -> None:
        """不传有效期则不写 `exp`（长期令牌由调用方自定声明）。"""
        codec = _codec()

        claims = codec.decode(codec.encode(_claims()))

        assert claims.get("exp") is None
        assert claims.get("iat") is not None

    def test_keeps_caller_iat(self) -> None:
        """调用方显式给了 `iat` 时不覆盖（审计时间以调用方为准）。"""
        codec = _codec()

        claims = codec.decode(codec.encode(_claims(iat=1_000_000)))

        assert claims.get("iat") == 1_000_000


class TestVerify(UnitCase):
    """验签：多公钥并行、非法串、过期与声明形态。"""

    def test_accepts_token_signed_by_other_configured_key(self) -> None:
        """轮换期口径：验签接受密钥集内任一把公钥（旧键签的令牌仍有效）。"""
        old = _ec_key("usr-old")
        new = _ec_key("usr-new")
        signer = JwtTokenCodec(keys=[old])

        rotated = JwtTokenCodec(keys=[old, new], active_kid="usr-new")

        assert rotated.decode(signer.encode(_claims())).get("sub") == "user-1"

    def test_rejects_malformed_token(self) -> None:
        """非 JWT 串一律抛认证错误（不泄露失败原因）。"""
        codec = _codec()

        with pytest.raises(AuthError) as exc:
            codec.decode("not-a-token")

        self.assert_error(exc.value, code=20001)

    def test_rejects_expired_beyond_leeway(self) -> None:
        """`exp` 早于「当前时间减容差」即过期。"""
        codec = _codec(leeway=DEFAULT_LEEWAY)

        token = codec.encode(_claims(), expires_in=-(DEFAULT_LEEWAY + 3600))

        with pytest.raises(AuthError) as exc:
            codec.decode(token)

        self.assert_error(exc.value, message="令牌已过期")

    def test_accepts_expiry_within_leeway(self) -> None:
        """容差窗口内刚过期的令牌仍放行（多实例时钟偏差）。"""
        codec = _codec(leeway=DEFAULT_LEEWAY)

        claims = codec.decode(codec.encode(_claims(), expires_in=-(DEFAULT_LEEWAY // 3)))

        assert claims.get("sub") == "user-1"

    def test_rejects_non_numeric_exp(self) -> None:
        """`exp` 不是数值即拒（字符串声明不能绕过有效期）。"""
        codec = _codec()
        private_pem, _public = pem_pair("RS256")
        forged = jwt.encode(
            {"alg": "RS256", "kid": "usr-a"},
            {"sub": "user-1", "exp": "tomorrow"},
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError) as exc:
            codec.decode(forged)

        self.assert_error(exc.value, code=20001)

    def test_rejects_boolean_exp(self) -> None:
        """布尔 `exp` 也拒（`True` 是 int 子类，不能当时间戳用）。"""
        codec = _codec()
        private_pem, _public = pem_pair("RS256")
        forged = jwt.encode(
            {"alg": "RS256", "kid": "usr-a"},
            {"sub": "user-1", "exp": True},
            RSAKey.import_key(private_pem),
        )

        with pytest.raises(AuthError) as exc:
            codec.decode(forged)

        self.assert_error(exc.value, code=20001)


class TestSigningKeySelection(UnitCase):
    """签名密钥选择：单私钥缺省 / active_kid / 多私钥 / 无可用私钥。"""

    def test_single_private_key_is_used(self) -> None:
        """只有一把私钥时无需 active_kid。"""
        codec = _codec("usr-a")

        assert _header(codec.encode(_claims())).get("kid") == "usr-a"

    def test_active_kid_selects_signing_key(self) -> None:
        """多把私钥时按 active_kid 签发（算法随密钥）。"""
        codec = _codec("usr-a", "usr-b", active_kid="usr-b")

        header = _header(codec.encode(_claims()))

        assert (header.get("kid"), header.get("alg")) == ("usr-b", "RS256")

    def test_multiple_private_keys_without_active_kid_is_rejected(self) -> None:
        """多把私钥但未指定 active_kid 即拒（不猜哪把）。"""
        codec = _codec("usr-a", "usr-b")

        with pytest.raises(ConfigError) as exc:
            codec.encode(_claims())

        self.assert_error(exc.value, code=40001, message="未指定")

    def test_unknown_active_kid_is_rejected(self) -> None:
        """active_kid 指向没有私钥的密钥即拒。"""
        codec = JwtTokenCodec(keys=[_rsa_key("usr-a", with_private=False)], active_kid="usr-a")

        with pytest.raises(ConfigError) as exc:
            codec.encode(_claims())

        self.assert_error(exc.value, code=40001, message="usr-a")

    def test_no_private_key_is_rejected(self) -> None:
        """密钥集里没有私钥时签发即拒（纯验签方不得签发）。"""
        codec = JwtTokenCodec(keys=[_rsa_key("usr-a", with_private=False)])

        with pytest.raises(ConfigError) as exc:
            codec.encode(_claims())

        self.assert_error(exc.value, code=40001)

    def test_custom_algorithm_whitelist(self) -> None:
        """算法白名单可收窄（只允许 ES256 时 RSA 令牌验不过）。"""
        es_key = _ec_key("usr-es")
        narrowed = JwtTokenCodec(keys=[es_key], algorithms=ConcurrentStableList(("ES256",)))

        assert list(narrowed._algorithms) == ["ES256"]
        assert narrowed.decode(narrowed.encode(_claims())).get("sub") == "user-1"

        rsa_only = JwtTokenCodec(keys=[es_key], algorithms=ConcurrentStableList(("RS256",)))
        with pytest.raises(AuthError):
            rsa_only.decode(narrowed.encode(_claims()))

    def test_default_algorithms_are_asymmetric(self) -> None:
        """缺省白名单只含非对称算法（对称算法一律不在其中）。"""
        codec = _codec()

        assert tuple(DEFAULT_ALGORITHMS) == ("RS256", "ES256")
        assert codec._algorithms == tuple(DEFAULT_ALGORITHMS)


class TestFactory(UnitCase):
    """工厂：读 `[security].keys` / `active_kid`，密钥缺失允许装配但使用时 fail-closed。"""

    def test_constructs_from_settings(self) -> None:
        """工厂按配置段构造编解码实现（构造期不因缺私钥而拒，签发的 fail-closed 由密钥选择用例覆盖）。"""
        codec = JwtTokenCodecFactory(Settings()).create()

        assert isinstance(codec, JwtTokenCodec)
        assert codec.plugin_name == "jwt"
        assert codec._algorithms == tuple(DEFAULT_ALGORITHMS)

    def test_signs_with_configured_keys(self) -> None:
        """配置了密钥与 active_kid 时可签发并自验。"""
        private_pem, public_pem = pem_pair("RS256")
        settings = Settings.model_validate(
            {
                "security": {
                    "keys": {"usr-1": {"algorithm": "RS256", "public_key": public_pem, "private_key": private_pem}},
                    "active_kid": "usr-1",
                }
            }
        )

        codec = JwtTokenCodecFactory(settings).create()
        token = codec.encode(_claims(), expires_in=60)

        assert _header(token).get("kid") == "usr-1"
        assert codec.decode(token).get("sub") == "user-1"
