"""真实密码策略（Kiwi 2862）。

为什么钉住：复杂度规则、有效期与历史重复是「改密能不能过关」的三道闸。规则读的是租户参数，参数缺失 /
写错时必须回落代码缺省而不是「什么都不校验」（回落成空规则等于复杂度门失效）；有效期判定差一天就是
「昨天刚改的密码今天被要求再改」；历史比对必须逐条走哈希校验，漏 `if hashed` 过滤会把空历史条目当成命中。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.password.default import (
    ACCOUNT_INACTIVE_LOCK_DAYS,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_MAX_LENGTH,
    DEFAULT_MIN_LENGTH,
    PASSWORD_HISTORY_COUNT_KEY,
    PASSWORD_MAX_AGE_DAYS_KEY,
    DefaultPasswordPolicy,
    _parse_bool,
    _parse_int,
    resolve_inactive_lock_days,
)
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2862)


class _MapConfig(BaseConfigSource):
    """系统参数取数替身（业务端口；不参与插件自动登记，仅回放给定键值）。"""

    auto_register = False

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        """初始化。

        Args:
            values: 键 → 值映射（未给出的键不返回，等价「未配置」）。
        """
        super().__init__()
        self._values = values

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键回放已配置值。

        Args:
            keys: 请求键。

        Returns:
            ConcurrentStableDict[str, str]: 命中值（未配置的键不出现）。
        """
        return ConcurrentStableDict({key: self._values[key] for key in keys if key in self._values})


def _config(**values: str) -> _MapConfig:
    """构造参数替身。

    Args:
        **values: 键值（点号键写不成关键字，故经字典直传）。

    Returns:
        _MapConfig: 参数替身。
    """
    return _MapConfig(ConcurrentStableDict(values))


def _hasher() -> Pbkdf2PasswordHasher:
    """口令哈希实现（取迭代下限，够真且不慢）。

    Returns:
        Pbkdf2PasswordHasher: 哈希实现。
    """
    return Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)


def _policy(config: BaseConfigSource | None = None) -> DefaultPasswordPolicy:
    """构造真实策略。

    Args:
        config: 参数来源（缺省空配置，全部回落代码缺省）。

    Returns:
        DefaultPasswordPolicy: 策略实例。
    """
    return DefaultPasswordPolicy(config=config or _config(), hasher=_hasher())


class TestValidate(UnitCase):
    """复杂度校验：缺省规则 / 逐项违规 / 参数覆盖与容错解析。"""

    async def test_compliant_password_passes(self) -> None:
        """满足全部缺省规则即通过。"""
        assert list(await _policy().validate("Passw0rd!")) == []

    async def test_reports_all_missing_rules(self) -> None:
        """多项不合规一次全报（按原因码表顺序）。"""
        violations = await _policy().validate("abc")

        assert list(violations) == ["too_short", "need_upper", "need_digit", "need_symbol"]

    async def test_reports_missing_lowercase(self) -> None:
        """缺小写字母报 need_lower（其余规则满足）。"""
        assert list(await _policy().validate("ABCD1234!")) == ["need_lower"]

    async def test_reports_too_long(self) -> None:
        """超过长度上限报 too_long。"""
        assert list(await _policy().validate("Aa1!" + "a" * DEFAULT_MAX_LENGTH)) == ["too_long"]

    async def test_bounds_are_based_on_defaults(self) -> None:
        """缺省长度阈值：下限 8、上限 128。"""
        assert (DEFAULT_MIN_LENGTH, DEFAULT_MAX_LENGTH) == (8, 128)

    async def test_username_inside_password_is_rejected(self) -> None:
        """口令含账号名即拒（大小写不敏感）。"""
        violations = await _policy().validate("Admin123!", username="ADMIN")

        assert list(violations) == ["username_included"]

    async def test_username_not_contained_passes(self) -> None:
        """未含账号名不产生该违规。"""
        assert list(await _policy().validate("Passw0rd!", username="admin")) == []

    async def test_no_username_skips_rule(self) -> None:
        """调用方未给账号名时不做包含判定。"""
        assert list(await _policy().validate("Passw0rd!", username=None)) == []

    async def test_tenant_rules_disable_checks(self) -> None:
        """租户关掉大小写 / 数字 / 符号规则后弱口令也通过。"""
        config = _config(
            **{
                "password.require_upper": "false",
                "password.require_lower": "false",
                "password.require_digit": "false",
                "password.require_symbol": "false",
                "password.min_length": "4",
            }
        )

        assert list(await _policy(config).validate("abcd")) == []

    async def test_tenant_length_override(self) -> None:
        """租户长度阈值覆盖缺省（更短的下限 + 更窄的上限）。"""
        config = _config(**{"password.min_length": "4", "password.max_length": "6"})

        assert list(await _policy(config).validate("Ab1!")) == []
        assert list(await _policy(config).validate("Ab1!xyz")) == ["too_long"]

    async def test_invalid_options_fall_back_to_defaults(self) -> None:
        """非法 / 缺省等形态都回落代码缺省（不静默关规则）。"""
        config = _config(
            **{
                "password.min_length": "abc",
                "password.max_length": "abc",
                "password.require_upper": "maybe",
                "password.require_lower": "YES",
                "password.require_digit": "0",
                "password.forbid_username": "on",
            }
        )

        violations = await _policy(config).validate("abcd", username="zzz")

        assert list(violations) == ["too_short", "need_upper", "need_symbol"]

    def test_relaxed_option_parsers(self) -> None:
        """宽松解析助手：布尔 / 空 / 越界 / 不可转换的取值口径。"""
        assert _parse_bool(True, False) is True
        assert _parse_bool(None, True) is True
        assert _parse_int(True, 7) == 7
        assert _parse_int(None, 7) == 7
        assert _parse_int(" 12 ", 0) == 12
        assert _parse_int("x", 7) == 7
        assert _parse_int("-1", 7, minimum=1) == 7

    async def test_zero_length_options_fall_back(self) -> None:
        """下限配成 0 视同非法（回落缺省，不允许「不校验长度」）。"""
        config = _config(**{"password.min_length": "0", "password.max_length": "0"})

        violations = await _policy(config).validate("abc")

        assert "too_short" in list(violations)
        assert "too_long" not in list(violations)


class TestExpired(UnitCase):
    """有效期：按租户天数阈值判定。"""

    async def test_default_threshold(self) -> None:
        """缺省 90 天：超过即过期，未超过不算。"""
        now = datetime(2026, 11, 29, 12, 0, 0)
        policy = _policy()

        assert DEFAULT_MAX_AGE_DAYS == 90
        assert await policy.expired(now - timedelta(days=91), now=now) is True
        assert await policy.expired(now - timedelta(days=89), now=now) is False

    async def test_tenant_override(self) -> None:
        """租户把有效期改成 30 天即按 30 天判。"""
        now = datetime(2026, 11, 29, 12, 0, 0)
        policy = _policy(_config(**{PASSWORD_MAX_AGE_DAYS_KEY: "30"}))

        assert await policy.expired(now - timedelta(days=31), now=now) is True
        assert await policy.expired(now - timedelta(days=29), now=now) is False

    async def test_invalid_override_falls_back(self) -> None:
        """非法 / 非正数阈值回落缺省 90 天。"""
        now = datetime(2026, 11, 29, 12, 0, 0)

        for raw in ("abc", "0", "-5", "true"):
            policy = _policy(_config(**{PASSWORD_MAX_AGE_DAYS_KEY: raw}))

            assert await policy.expired(now - timedelta(days=100), now=now) is True
            assert await policy.expired(now - timedelta(days=10), now=now) is False

    async def test_now_defaults_to_current_time(self) -> None:
        """未注入当前时间时取系统 UTC 时间（调用方无需自己算）。"""
        policy = _policy()
        long_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=DEFAULT_MAX_AGE_DAYS + 10)

        assert await policy.expired(long_ago) is True


class TestReused(UnitCase):
    """历史重复：逐条哈希校验，空条目跳过。"""

    async def test_hits_history(self) -> None:
        """命中任一历史哈希即判重复。"""
        hasher = _hasher()
        history = ConcurrentStableList([hasher.hash("OldPass1!"), hasher.hash("Passw0rd!")])

        assert await DefaultPasswordPolicy(config=_config(), hasher=hasher).reused("Passw0rd!", history=history)

    async def test_misses_history(self) -> None:
        """都不命中即不重复。"""
        hasher = _hasher()
        history = ConcurrentStableList([hasher.hash("OldPass1!"), hasher.hash("OldPass2!")])

        assert not await DefaultPasswordPolicy(config=_config(), hasher=hasher).reused("Passw0rd!", history=history)

    async def test_empty_history_is_not_reused(self) -> None:
        """空历史不重复（首次改密）。"""
        assert not await _policy().reused("Passw0rd!", history=ConcurrentStableList())

    async def test_blank_history_entries_are_skipped(self) -> None:
        """历史里的空值不参与比对（避免空串被当成命中）。"""
        hasher = _hasher()
        history = ConcurrentStableList(["", hasher.hash("Passw0rd!")])

        assert await DefaultPasswordPolicy(config=_config(), hasher=hasher).reused("Passw0rd!", history=history)


class TestHistoryCount(UnitCase):
    """历史条数：租户可覆盖，非法回落缺省。"""

    async def test_default(self) -> None:
        """未配置取平台缺省 5 条。"""
        assert await _policy().history_count() == 5

    async def test_tenant_override(self) -> None:
        """租户配置覆盖条数。"""
        assert await _policy(_config(**{PASSWORD_HISTORY_COUNT_KEY: "3"})).history_count() == 3

    async def test_invalid_falls_back(self) -> None:
        """非法 / 非正数回落缺省。"""
        for raw in ("abc", "0", "true"):
            assert await _policy(_config(**{PASSWORD_HISTORY_COUNT_KEY: raw})).history_count() == 5


class TestInactiveLockDays(UnitCase):
    """未登录自动锁定天数：缺省 180，可配可回落。"""

    async def test_default(self) -> None:
        """未配置取平台缺省。"""
        assert ACCOUNT_INACTIVE_LOCK_DAYS == 180
        assert await resolve_inactive_lock_days(_config()) == 180

    async def test_override(self) -> None:
        """租户配置覆盖。"""
        assert await resolve_inactive_lock_days(_config(**{"account.inactive_lock_days": "30"})) == 30

    async def test_invalid_falls_back(self) -> None:
        """非法 / 非正数回落缺省。"""
        for raw in ("abc", "0", "-1", "true"):
            assert await resolve_inactive_lock_days(_config(**{"account.inactive_lock_days": raw})) == 180
