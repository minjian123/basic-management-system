"""安全原语缺省实现（Kiwi 2858）。

为什么钉住：安全原语的占位实现与其它域的「恒定通过」相反，必须 **fail-closed**——口令哈希若「恒定通过」，
任何口令都能登录；令牌编解码若「恒定通过」，任何字符串都是有效令牌；会话安全若「恒定通过」，会话伪造与
登出失效全部失去意义。这里把三者的拒绝语义逐条钉死，防止后续「顺手统一成占位放行」。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import AuthError, ConfigError
from bms_core.security.null import NullPasswordHasher, NullSessionSecurity, NullTokenCodec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2858)


class TestNullPasswordHasher(UnitCase):
    """口令哈希占位：不生成哈希、不校验通过、恒要求重算。"""

    def test_hash_is_rejected(self) -> None:
        """生成哈希即报配置错误（未选定真实实现）。"""
        hasher = NullPasswordHasher()

        with pytest.raises(ConfigError) as exc:
            hasher.hash("secret")

        self.assert_error(exc.value, code=40001, message="password_hasher")

    def test_verify_never_passes(self) -> None:
        """校验恒定拒绝（不泄露任何信息）。"""
        hasher = NullPasswordHasher()

        assert hasher.verify("secret", "whatever") is False
        assert hasher.verify("", "") is False

    def test_needs_rehash_always_true(self) -> None:
        """占位串一律视为过期（接入真实实现后强制重算）。"""
        assert NullPasswordHasher().needs_rehash("whatever") is True

    def test_is_placeholder(self) -> None:
        """标记为占位实现（启动校验与清单可见）。"""
        assert isinstance(NullPasswordHasher(), BaseNullObject)


class TestNullTokenCodec(UnitCase):
    """令牌编解码占位：不签发、不验签。"""

    def test_encode_is_rejected(self) -> None:
        """签发即报配置错误。"""
        codec = NullTokenCodec()

        with pytest.raises(ConfigError) as exc:
            codec.encode(ConcurrentStableDict({"sub": "user-1"}), expires_in=60)

        self.assert_error(exc.value, code=40001, message="token_codec")

    def test_decode_is_rejected(self) -> None:
        """任何令牌都视为非法（含空串）。"""
        codec = NullTokenCodec()

        for token in ("", "any.token.value"):
            with pytest.raises(AuthError) as exc:
                codec.decode(token)

            self.assert_error(exc.value, code=20001)


class TestNullSessionSecurity(UnitCase):
    """会话安全占位：三个方法一律拒绝。"""

    def test_new_session_id_is_rejected(self) -> None:
        """不生成会话 id。"""
        with pytest.raises(ConfigError) as exc:
            NullSessionSecurity().new_session_id()

        self.assert_error(exc.value, code=40001, message="session_security")

    def test_fingerprint_is_rejected(self) -> None:
        """不生成会话指纹。"""
        with pytest.raises(ConfigError) as exc:
            NullSessionSecurity().fingerprint(ip="127.0.0.1", user_agent="curl")

        self.assert_error(exc.value, code=40001, message="session_security")

    def test_blacklist_key_is_rejected(self) -> None:
        """不生成黑名单键（登出 / 强踢不得静默失效）。"""
        with pytest.raises(ConfigError) as exc:
            NullSessionSecurity().blacklist_key("jti-1")

        self.assert_error(exc.value, code=40001, message="session_security")
