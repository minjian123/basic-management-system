"""敏感数据加密能力（`secret_cipher`）测试（阶段十 04_01；共享 Kiwi 用例 3632）。

覆盖：AES-256-GCM 多密钥加密 / 解密 / 轮换、密文格式与随机 nonce、非法密钥与非法密文全分支、
fail-closed 空实现、`[secret_cipher]` 配置模型 / 环境变量覆盖、工厂与提供者解析。
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import OpenSettings, SecretCipherSettings, load_settings
from bms_core.core.exceptions import ConfigError
from bms_core.security.aesgcm import (
    SECRET_CIPHER_PREFIX,
    AesGcmSecretCipher,
    AesGcmSecretCipherFactory,
)
from bms_core.security.base import BaseSecretCipher, get_secret_cipher
from bms_core.security.null import NullSecretCipher
from bms_core.testing.case import UnitCase
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3632)

_KEY1_RAW = bytes(range(1, 33))
_KEY2_RAW = bytes(range(33, 65))


def _b64(raw: bytes) -> str:
    """base64url 无填充编码。"""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


_KEY1 = _b64(_KEY1_RAW)
_KEY2 = _b64(_KEY2_RAW)


def _keys(**values: object) -> ConcurrentStableDict[str, str]:
    """构造密钥集（仅测试用关键字形式）。"""
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for kid, value in values.items():
        result.set(kid, cast("str", value))
    return result


class TestAesGcmCipher(UnitCase):
    """AES-256-GCM 加密 / 解密 / 轮换与错误分支。"""

    def test_roundtrip_prefix_and_random_nonce(self) -> None:
        """加密往返一致；密文带前缀与 kid；同明文两次 nonce 不同。"""
        cipher = AesGcmSecretCipher(keys=_keys(k1=_KEY1))

        first = cipher.encrypt("whsec_测试-key")
        second = cipher.encrypt("whsec_测试-key")

        assert first.startswith(f"{SECRET_CIPHER_PREFIX}:k1:")
        assert first != second
        assert cipher.decrypt(first) == "whsec_测试-key"
        assert cipher.decrypt(second) == "whsec_测试-key"

    def test_decrypt_rejects_invalid_ciphertexts(self) -> None:
        """非字符串 / 段数错 / 前缀错 / 空 kid / 空 token / 未知 kid / base64 非法 / 过短 → ConfigError。"""
        cipher = AesGcmSecretCipher(keys=_keys(k1=_KEY1))
        valid = cipher.encrypt("plain")
        token = valid.rsplit(":", 1)[1]
        malformed: Any = (
            cast("Any", None),
            "enc:v1:k1",
            "enc:v2:k1:" + token,
            "enc:v1::" + token,
            "enc:v1:k1:",
            "enc:v1:k9:" + token,
            "enc:v1:k1:!!!!",
            "enc:v1:k1:" + _b64(b"short"),
        )
        for value in malformed:
            with pytest.raises(ConfigError):
                cipher.decrypt(value)

    def test_decrypt_rejects_tampered_tag(self) -> None:
        """篡改密文尾部（认证标签）→ ConfigError 密文校验失败。"""
        cipher = AesGcmSecretCipher(keys=_keys(k1=_KEY1))
        valid = cipher.encrypt("tamper-target")
        head, token = valid.rsplit(":", 1)
        raw = bytearray(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        raw[-1] ^= 0xFF
        tampered = f"{head}:{_b64(bytes(raw))}"

        with pytest.raises(ConfigError, match="密文校验失败"):
            cipher.decrypt(tampered)

    def test_decrypt_rejects_invalid_utf8_plaintext(self) -> None:
        """认证通过的字节不是合法 UTF-8 → ConfigError 密文内容非法。"""
        cipher = AesGcmSecretCipher(keys=_keys(k1=_KEY1))
        nonce = b"123456789012"
        sealed = AESGCM(_KEY1_RAW).encrypt(nonce, b"\xff\xfe", None)
        text = f"{SECRET_CIPHER_PREFIX}:k1:{_b64(nonce + sealed)}"

        with pytest.raises(ConfigError, match="密文内容非法"):
            cipher.decrypt(text)

    def test_multi_key_rotation_and_unknown_key(self) -> None:
        """多密钥并存：新密文用 active_kid，旧密文仍可由旧 kid 解密；缺少旧 kid 则拒绝。"""
        old = AesGcmSecretCipher(keys=_keys(k1=_KEY1))
        rotated = AesGcmSecretCipher(keys=_keys(k1=_KEY1, k2=_KEY2), active_kid="k2")
        only_new = AesGcmSecretCipher(keys=_keys(k2=_KEY2), active_kid="k2")

        old_ciphertext = old.encrypt("legacy")
        new_ciphertext = rotated.encrypt("fresh")

        assert new_ciphertext.startswith(f"{SECRET_CIPHER_PREFIX}:k2:")
        assert rotated.decrypt(old_ciphertext) == "legacy"
        assert rotated.decrypt(new_ciphertext) == "fresh"
        with pytest.raises(ConfigError, match="密文密钥标识未登记"):
            only_new.decrypt(old_ciphertext)

    def test_invalid_key_configuration_rejected(self) -> None:
        """空 kid / 非字符串密钥 / 非法 base64 / 长度非 32 / active_kid 未登记 / 多密钥缺 active_kid。"""
        cases: Any = (
            _keys(**{"": _KEY1}),
            cast("Any", ConcurrentStableDict({"k1": 123})),
            _keys(k1="!!!!"),
            _keys(k1=_b64(b"too-short")),
        )
        for keys in cases:
            with pytest.raises(ConfigError):
                AesGcmSecretCipher(keys=keys)

        with pytest.raises(ConfigError, match="active_kid"):
            AesGcmSecretCipher(keys=_keys(k1=_KEY1), active_kid="k9")
        with pytest.raises(ConfigError, match="多把加密密钥"):
            AesGcmSecretCipher(keys=_keys(k1=_KEY1, k2=_KEY2))

    def test_empty_keys_fail_closed_on_encrypt(self) -> None:
        """空密钥集允许装配；加密时 fail-closed。"""
        cipher = AesGcmSecretCipher(keys=ConcurrentStableDict())

        with pytest.raises(ConfigError, match="未配置加密密钥"):
            cipher.encrypt("any")

    def test_factory_reads_settings(self) -> None:
        """工厂按 `[secret_cipher]` 密钥与 active_kid 构造实现。"""
        settings = load_settings().model_copy(
            update={
                "secret_cipher": SecretCipherSettings(
                    provider="aesgcm", keys=_keys(k1=_KEY1, k2=_KEY2), active_kid="k2"
                )
            }
        )
        cipher = AesGcmSecretCipherFactory(settings).create()

        ciphertext = cipher.encrypt("from-factory")

        assert ciphertext.startswith(f"{SECRET_CIPHER_PREFIX}:k2:")
        assert cipher.decrypt(ciphertext) == "from-factory"


class TestNullSecretCipher(UnitCase):
    """fail-closed 空实现。"""

    def test_encrypt_and_decrypt_rejected(self) -> None:
        """未配置真实实现时加解密均拒绝（40001）。"""
        cipher = NullSecretCipher()

        assert isinstance(cipher, BaseNullObject)
        with pytest.raises(ConfigError) as enc_exc:
            cipher.encrypt("secret")
        self.assert_error(enc_exc.value, code=40001, message="secret_cipher")
        with pytest.raises(ConfigError) as dec_exc:
            cipher.decrypt("enc:v1:k1:x")
        self.assert_error(dec_exc.value, code=40001, message="secret_cipher")


class TestSecretCipherSettingsAndProvider(UnitCase):
    """配置模型、环境变量覆盖与提供者解析。"""

    def test_defaults_and_env_override(self) -> None:
        """默认空密钥 / 空 active_kid；环境变量 JSON 覆盖密钥集与 active_kid。"""
        base = load_settings()
        assert base.secret_cipher.provider == "aesgcm"
        assert base.secret_cipher.active_kid == ""
        assert dict(base.secret_cipher.keys) == {}
        assert OpenSettings().webhook_allow_private_hosts is False

        self.monkeypatch.setenv("BMS_SECRET_CIPHER__KEYS", json.dumps({"k1": _KEY1}))
        self.monkeypatch.setenv("BMS_SECRET_CIPHER__ACTIVE_KID", "k1")
        self.monkeypatch.setenv("BMS_OPEN__WEBHOOK_ALLOW_PRIVATE_HOSTS", "true")
        overridden = load_settings()

        assert overridden.secret_cipher.keys["k1"] == _KEY1
        assert overridden.secret_cipher.active_kid == "k1"
        assert overridden.open.webhook_allow_private_hosts is True


class TestSecretCipherProvider(ServiceUnitCase):
    """按配置解析应用级加密实现。"""

    def test_get_secret_cipher_resolves_configured_provider(self) -> None:
        """`[secret_cipher].provider = aesgcm` 解析为真实实现。"""
        request = cast("Any", SimpleNamespace(app=self.app))

        cipher = get_secret_cipher(request)

        assert isinstance(cipher, BaseSecretCipher)
        assert isinstance(cipher, AesGcmSecretCipher)
