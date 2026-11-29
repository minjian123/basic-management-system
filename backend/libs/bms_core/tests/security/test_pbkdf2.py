"""PBKDF2 口令哈希（Kiwi 2859）。

为什么钉住：哈希串是**自描述**的（算法 / 迭代次数 / 盐 / 摘要四段），校验与「是否需重算」全靠解析它——
解析放宽一格（少一段也当合法、盐长不校验）就等于接受弱哈希；迭代次数下限若被配置绕过，口令强度会静默
回到不安全档；校验若抛出异常而非恒 `False`，账号探测就有了可区分的响应。以上逐条钉死。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import base64

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.security.pbkdf2 import (
    PBKDF2_HASH,
    PBKDF2_ITERATIONS,
    PBKDF2_KEY_BYTES,
    PBKDF2_MIN_ITERATIONS,
    PBKDF2_PREFIX,
    PBKDF2_SALT_BYTES,
    Pbkdf2PasswordHasher,
    Pbkdf2PasswordHasherFactory,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2859)

_ITERATIONS = PBKDF2_MIN_ITERATIONS
"""用例统一取迭代下限（再低即拒），避免逐例跑满 60 万次派生。"""


def _hasher(iterations: int = _ITERATIONS) -> Pbkdf2PasswordHasher:
    """构造哈希实现。

    Args:
        iterations: 迭代次数。

    Returns:
        Pbkdf2PasswordHasher: 哈希实现。
    """
    return Pbkdf2PasswordHasher(iterations=iterations)


def _segment(count: int = PBKDF2_SALT_BYTES) -> str:
    """构造一段合法 base64（用于拼装非法哈希串）。

    Args:
        count: 原始字节数。

    Returns:
        str: base64 串。
    """
    return base64.b64encode(b"\x01" * count).decode("ascii")


class TestHashFormat(UnitCase):
    """哈希串：自描述四段 + 盐随机。"""

    def test_self_describing_format(self) -> None:
        """哈希串为 `前缀$迭代次数$盐$摘要` 四段。"""
        hashed = _hasher().hash("Passw0rd!")

        parts = hashed.split("$")

        assert len(parts) == 4
        assert parts[0] == PBKDF2_PREFIX == f"pbkdf2_{PBKDF2_HASH}"
        assert parts[1] == str(_ITERATIONS)
        assert len(base64.b64decode(parts[2])) == PBKDF2_SALT_BYTES
        assert len(base64.b64decode(parts[3])) == PBKDF2_KEY_BYTES

    def test_salt_makes_hashes_unique(self) -> None:
        """同一口令两次哈希不同（每次新盐）。"""
        hasher = _hasher()

        assert hasher.hash("Passw0rd!") != hasher.hash("Passw0rd!")

    def test_constants(self) -> None:
        """常量口径：摘要算法 / 缺省迭代 / 下限 / 盐长 / 密钥长。"""
        assert (PBKDF2_HASH, PBKDF2_ITERATIONS, PBKDF2_MIN_ITERATIONS) == ("sha256", 600_000, 100_000)
        assert (PBKDF2_SALT_BYTES, PBKDF2_KEY_BYTES) == (16, 32)


class TestVerify(UnitCase):
    """校验：常量时间比对 + 非法串恒 False。"""

    def test_accepts_correct_password(self) -> None:
        """正确口令通过。"""
        hasher = _hasher()

        assert hasher.verify("Passw0rd!", hasher.hash("Passw0rd!")) is True

    def test_rejects_wrong_password(self) -> None:
        """错误口令不通过（同一哈希串）。"""
        hasher = _hasher()
        hashed = hasher.hash("Passw0rd!")

        assert hasher.verify("passw0rd!", hashed) is False
        assert hasher.verify("", hashed) is False

    def test_rejects_malformed_strings(self) -> None:
        """段数 / 前缀 / 迭代次数 / 盐长 / base64 任一非法都恒 False（不抛错）。"""
        hasher = _hasher()
        salt = _segment()
        digest = _segment(PBKDF2_KEY_BYTES)
        malformed = (
            "",
            f"{PBKDF2_PREFIX}${_ITERATIONS}${salt}",
            f"scrypt$100$ {_ITERATIONS}${salt}${digest}",
            f"{PBKDF2_PREFIX}$0${salt}${digest}",
            f"{PBKDF2_PREFIX}$-5${salt}${digest}",
            f"{PBKDF2_PREFIX}${_ITERATIONS}${_segment(8)}${digest}",
            f"{PBKDF2_PREFIX}$not-a-number${salt}${digest}",
            f"{PBKDF2_PREFIX}${_ITERATIONS}$!!!!${digest}",
            f"{PBKDF2_PREFIX}${_ITERATIONS}${salt}$!!!!",
        )

        assert [hasher.verify("Passw0rd!", hashed) for hashed in malformed] == [False] * len(malformed)

    def test_uses_iterations_from_stored_string(self) -> None:
        """校验按串内迭代次数派生（旧参数哈希不因实例参数变化而失效）。"""
        old = _hasher(200_000).hash("Passw0rd!")

        assert _hasher().verify("Passw0rd!", old) is True


class TestNeedsRehash(UnitCase):
    """参数升级判定：串非法或参数不一致即要求重算。"""

    def test_current_parameters_need_no_rehash(self) -> None:
        """当前参数生成的串不需重算。"""
        hasher = _hasher()

        assert hasher.needs_rehash(hasher.hash("Passw0rd!")) is False

    def test_parameter_changes_need_rehash(self) -> None:
        """迭代次数 / 前缀 / 盐长 / 摘要长任一变化都要求重算。"""
        current = _hasher().hash("Passw0rd!")
        salt, digest = current.split("$")[2], current.split("$")[3]
        candidates = (
            current,
            _hasher(200_000).hash("Passw0rd!"),
            f"scrypt${_ITERATIONS}${salt}${digest}",
            f"{PBKDF2_PREFIX}${_ITERATIONS}${_segment(8)}${digest}",
            f"{PBKDF2_PREFIX}${_ITERATIONS}${salt}${_segment(8)}",
        )

        assert [_hasher().needs_rehash(hashed) for hashed in candidates] == [False, True, True, True, True]

    def test_malformed_string_needs_rehash(self) -> None:
        """串非法视为过期（接入新实现后强制重算）。"""
        assert _hasher().needs_rehash("garbage") is True


class TestConfiguration(UnitCase):
    """构造与工厂：迭代次数下限与配置解析。"""

    def test_rejects_iterations_below_floor(self) -> None:
        """迭代次数低于下限即拒（防配置误设削弱强度）。"""
        with pytest.raises(ConfigError) as exc:
            _hasher(PBKDF2_MIN_ITERATIONS - 1)

        self.assert_error(exc.value, code=40001, message=str(PBKDF2_MIN_ITERATIONS))

    def test_factory_uses_default_iterations(self) -> None:
        """未配置时取平台缺省迭代次数。"""
        hasher = Pbkdf2PasswordHasherFactory(Settings()).create()

        assert hasher._iterations == PBKDF2_ITERATIONS
        assert hasher.plugin_name == "pbkdf2"

    def test_factory_reads_option(self) -> None:
        """`[password_hasher].options.iterations` 覆盖缺省。"""
        settings = Settings.model_validate(
            {"password_hasher": {"provider": "pbkdf2", "options": {"iterations": _ITERATIONS}}}
        )

        assert Pbkdf2PasswordHasherFactory(settings).create()._iterations == _ITERATIONS

    def test_factory_rejects_unparsable_option(self) -> None:
        """选项不可转整数即拒（不静默回落缺省）。"""
        candidates: ConcurrentStableList[object] = ConcurrentStableList(("many", [], {"n": 1}))
        for raw in candidates:
            settings = Settings.model_validate({"password_hasher": {"options": {"iterations": raw}}})

            with pytest.raises(ConfigError) as exc:
                Pbkdf2PasswordHasherFactory(settings).create()

            self.assert_error(exc.value, code=40001, message="配置非法")
