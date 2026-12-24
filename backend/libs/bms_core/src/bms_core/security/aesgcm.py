"""security 能力域真实实现：敏感数据加密（AES-256-GCM 多密钥，04_01）。

- 密文格式自描述：`enc:v1:{kid}:{token}`，`token = base64url(nonce || 密文 || tag)`（无填充）；
  nonce 固定 12 字节、每密文唯一随机；tag 16 字节由 AESGCM 认证加密产出；
- 密钥集 `kid → base64url 无填充 32 字节密钥`；`active_kid` 指定新加密密钥，多把密钥并存解密
  （灰度轮换：旧密文仍可由旧 `kid` 解密，新密文用新 `kid` 加密）；
- 空密钥集允许装配、使用时 fail-closed（`ConfigError`）；非法密钥 / 非法 `active_kid` / 多密钥缺
  `active_kid` 构造期即拒（`ConfigError`）；错误信息不携带明文 / 密文 / 密钥原文。
"""

from __future__ import annotations

import base64
import binascii
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.core.factory import BasePluginFactory
from bms_core.security.base import BaseSecretCipher

__all__ = [
    "SECRET_CIPHER_KEY_BYTES",
    "SECRET_CIPHER_NONCE_BYTES",
    "SECRET_CIPHER_PREFIX",
    "SECRET_CIPHER_TAG_BYTES",
    "AesGcmSecretCipher",
    "AesGcmSecretCipherFactory",
]

SECRET_CIPHER_PREFIX = "enc:v1"
"""密文算法版本前缀（换算法开 v2，解密按前缀分派）。"""

SECRET_CIPHER_NONCE_BYTES = 12
"""AES-GCM nonce 长度（字节；96 位标准推荐值，每次加密随机生成）。"""

SECRET_CIPHER_KEY_BYTES = 32
"""AES-256 密钥长度（字节）。"""

SECRET_CIPHER_TAG_BYTES = 16
"""AES-GCM 认证标签长度（字节）。"""

_SEPARATOR = ":"
"""密文段分隔符。"""


def _decode_b64url(text: str) -> bytes:
    """严格解码 base64url 无填充串（非法字符 / 长度即拒）。

    Args:
        text: base64url 编码文本。

    Returns:
        bytes: 解码结果。

    Raises:
        ConfigError: 编码非法（40001）。
    """
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise ConfigError("密钥编码非法（须为 base64url 无填充）") from exc


def _decode_key(kid: str, raw: object) -> bytes:
    """解码并校验单把加密密钥。

    Args:
        kid: 密钥标识（用于错误定位）。
        raw: 原始密钥文本（base64url 无填充 32 字节）。

    Returns:
        bytes: 32 字节密钥材料。

    Raises:
        ConfigError: 密钥为空 / 非字符串 / 编码非法 / 长度非 32 字节（40001）。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"加密密钥为空或非字符串：{kid}")
    key = _decode_b64url(raw.strip())
    if len(key) != SECRET_CIPHER_KEY_BYTES:
        raise ConfigError(f"加密密钥长度非法（须为 {SECRET_CIPHER_KEY_BYTES} 字节）：{kid}")
    return key


class AesGcmSecretCipher(BaseSecretCipher):
    """AES-256-GCM 敏感数据加密实现（多密钥并存 + active_kid 轮换）。"""

    plugin_name: str = "aesgcm"

    def __init__(self, *, keys: ConcurrentStableDict[str, str], active_kid: str = "") -> None:
        """初始化（校验密钥集与 active_kid）。

        Args:
            keys: 密钥集（kid → base64url 无填充 32 字节密钥；空集允许装配、使用时 fail-closed）。
            active_kid: 新加密密钥的 kid（多密钥必填；单密钥可留空自动选用）。

        Raises:
            ConfigError: kid 为空 / 密钥非法 / active_kid 未登记 / 多密钥缺 active_kid（40001）。
        """
        super().__init__()
        self._keys: ConcurrentStableDict[str, bytes] = ConcurrentStableDict()
        for kid, raw in keys.items():
            if not kid:
                raise ConfigError("加密密钥标识不得为空")
            self._keys.set(kid, _decode_key(kid, raw))
        if active_kid:
            if active_kid not in self._keys:
                raise ConfigError(f"active_kid 未在密钥集登记：{active_kid}")
        elif len(self._keys) > 1:
            raise ConfigError("多把加密密钥须配置 active_kid")
        self._active_kid = active_kid

    def encrypt(self, plaintext: str) -> str:
        """加密明文（随机 nonce + AES-256-GCM）。

        Args:
            plaintext: 待加密明文。

        Returns:
            str: `enc:v1:{kid}:{base64url(nonce||密文||tag)}`。

        Raises:
            ConfigError: 未配置加密密钥（40001）。
        """
        kid, key = self._select_key()
        nonce = secrets.token_bytes(SECRET_CIPHER_NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
        token = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")
        return _SEPARATOR.join((SECRET_CIPHER_PREFIX, kid, token))

    def decrypt(self, ciphertext: str) -> str:
        """解密密文（按密文内 kid 选键）。

        Args:
            ciphertext: 密文串。

        Returns:
            str: 解密后的明文。

        Raises:
            ConfigError: 密文格式非法 / 密钥标识未登记 / 认证校验失败 / 明文非 UTF-8（40001）。
        """
        if not isinstance(ciphertext, str):  # pyright: ignore[reportUnnecessaryIsInstance]  # 运行期防御非契约调用
            raise ConfigError("密文格式非法")
        parts = ciphertext.split(_SEPARATOR)
        if len(parts) != 4:
            raise ConfigError("密文格式非法")
        if f"{parts[0]}:{parts[1]}" != SECRET_CIPHER_PREFIX:
            raise ConfigError("密文格式非法")
        kid, token = parts[2], parts[3]
        if not kid or not token:
            raise ConfigError("密文格式非法")
        key = self._keys.get(kid)
        if key is None:
            raise ConfigError("密文密钥标识未登记")
        raw = _decode_b64url(token)
        if len(raw) < SECRET_CIPHER_NONCE_BYTES + SECRET_CIPHER_TAG_BYTES:
            raise ConfigError("密文格式非法")
        nonce = raw[:SECRET_CIPHER_NONCE_BYTES]
        body = raw[SECRET_CIPHER_NONCE_BYTES:]
        try:
            plaintext = AESGCM(key).decrypt(nonce, body, None)
        except InvalidTag as exc:
            raise ConfigError("密文校验失败") from exc
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigError("密文内容非法") from exc

    def _select_key(self) -> tuple[str, bytes]:
        """选择新加密使用的密钥（active_kid → 唯一密钥 → 未配置拒绝）。

        Returns:
            tuple[str, bytes]: （kid, 32 字节密钥）。

        Raises:
            ConfigError: 未配置加密密钥（40001）。
        """
        if self._active_kid:
            return self._active_kid, self._keys[self._active_kid]
        if len(self._keys) == 1:
            kid = next(iter(self._keys))
            return kid, self._keys[kid]
        raise ConfigError("未配置加密密钥（secret_cipher.keys 为空）")


class AesGcmSecretCipherFactory(BasePluginFactory[AesGcmSecretCipher]):
    """AES-256-GCM 加密实现工厂（读 `[secret_cipher]` 配置节）。"""

    plugin_key: str = "secret_cipher"
    plugin_name: str = "aesgcm"

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（取 `[secret_cipher].keys` / `active_kid`）。
        """
        self._settings = settings

    def create(self, options: None = None) -> AesGcmSecretCipher:
        """构造加密实现。

        Args:
            options: 未使用（零参口径）。

        Returns:
            AesGcmSecretCipher: 加密实现实例。
        """
        _ = options
        selection = self._settings.secret_cipher
        return AesGcmSecretCipher(keys=selection.keys, active_kid=selection.active_kid)
