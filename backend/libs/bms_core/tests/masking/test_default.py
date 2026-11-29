"""真实脱敏实现（Kiwi 2865）。

为什么钉住：脱敏在序列化期执行，**不能抛错**（一次异常就整篇响应失败），所以「未知策略兜底全掩码」与
「未声明字段原样返回」这两条退化必须钉死；策略解析顺序（注册 / 声明 / 同名字段）决定同一字段在不同入口
掩成什么，顺序写错会让显式声明的策略被同名字段规则顶掉；明文放行**只能**由 `data:plain` 权限决定，占位
权限检查器一律按「无权限」处理（否则未接 RBAC 时全站明文）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import PluginError
from bms_core.masking.default import (
    DEFAULT_MASK_CHAR,
    OPTION_MASK_CHAR,
    OPTION_RULES,
    DefaultMasker,
    MaskerOptions,
)
from bms_core.masking.null import NullMasker
from bms_core.permission.base import BasePermissionChecker
from bms_core.permission.null import NullPermissionChecker
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2865)


class _AllowingChecker(BasePermissionChecker):
    """权限检查器替身：恒定持码（业务端口，不参与插件自动登记）。"""

    auto_register = False

    def check(self, code: str) -> bool:
        """恒定允许。

        Args:
            code: 权限码。

        Returns:
            bool: True。
        """
        return True


def _masker(
    *,
    allow_plain: bool = False,
    mask_char: str = DEFAULT_MASK_CHAR,
    rules: ConcurrentStableDict[str, str] | None = None,
) -> DefaultMasker:
    """构造真实脱敏实现。

    Args:
        allow_plain: 权限检查器是否持明文权限（False 用占位实现，按无权限处理）。
        mask_char: 掩码字符。
        rules: 启动期字段 → 策略映射。

    Returns:
        DefaultMasker: 脱敏实现。
    """
    checker: BasePermissionChecker = _AllowingChecker() if allow_plain else NullPermissionChecker()
    return DefaultMasker(checker=checker, mask_char=mask_char, rules=rules)


class TestOptions(UnitCase):
    """配置选项解析：缺省 / 覆盖 / 非法拒启。"""

    def test_defaults(self) -> None:
        """未配置时掩码字符为 `*`、规则表为空。"""
        options = MaskerOptions.from_options()

        assert options.mask_char == DEFAULT_MASK_CHAR == "*"
        assert dict(options.rules) == {}

    def test_overrides(self) -> None:
        """掩码字符与规则表按配置覆盖。"""
        options = MaskerOptions.from_options(
            ConcurrentStableDict({OPTION_MASK_CHAR: "#", OPTION_RULES: {"phone": "phone", "secret": "custom"}})
        )

        assert options.mask_char == "#"
        assert dict(options.rules) == {"phone": "phone", "secret": "custom"}

    def test_empty_mask_char_falls_back(self) -> None:
        """空掩码字符视同未配置（回落缺省，不因空串拒启）。"""
        assert MaskerOptions.from_options(ConcurrentStableDict({OPTION_MASK_CHAR: ""})).mask_char == "*"

    def test_multi_char_mask_char_is_rejected(self) -> None:
        """多字符掩码字符拒启。"""
        with pytest.raises(PluginError) as exc:
            MaskerOptions.from_options(ConcurrentStableDict({OPTION_MASK_CHAR: "**"}))

        self.assert_error(exc.value, code=40002, message="单字符")

    def test_rules_must_be_mapping(self) -> None:
        """规则表非映射即拒启。"""
        options: ConcurrentStableDict[str, object] = ConcurrentStableDict({OPTION_RULES: ["phone"]})

        with pytest.raises(PluginError) as exc:
            MaskerOptions.from_options(options)

        self.assert_error(exc.value, code=40002, message="映射")

    def test_rules_keys_and_values_must_be_strings(self) -> None:
        """规则表键 / 值须为非空字符串（逐条校验，不静默丢弃）。"""
        for mapping in cast("Any", ({1: "phone"}, {"phone": 1}, {"phone": ""}, {"": "phone"})):
            options: ConcurrentStableDict[str, object] = ConcurrentStableDict({OPTION_RULES: mapping})

            with pytest.raises(PluginError) as exc:
                MaskerOptions.from_options(options)

            self.assert_error(exc.value, code=40002)


class TestConstructor(UnitCase):
    """构造：掩码字符校验与规则预登记。"""

    def test_rejects_invalid_mask_char(self) -> None:
        """掩码字符非单字符即拒（不静默回落）。"""
        with pytest.raises(PluginError) as exc:
            DefaultMasker(checker=NullPermissionChecker(), mask_char="")

        self.assert_error(exc.value, code=40002, message="单字符")

    def test_rules_are_registered(self) -> None:
        """启动期规则表直接进字段登记（装配即可用）。"""
        masker = _masker(rules=ConcurrentStableDict({"phone": "phone"}))

        assert set(masker.masked_fields) == {"phone"}
        assert masker.mask("phone", "13812345678") == "138****5678"


class TestMaskDispatch(UnitCase):
    """掩码分派：解析顺序 / 退化 / 非字符串 / 明文权限。"""

    def test_none_value_passes_through(self) -> None:
        """空值不掩码（保持 NULL 语义）。"""
        assert _masker(rules=ConcurrentStableDict({"phone": "phone"})).mask("phone", None) is None

    def test_registered_rule_wins(self) -> None:
        """显式登记的策略优先于字段同名策略。"""
        masker = _masker(rules=ConcurrentStableDict({"phone": "custom"}))

        assert masker.mask("phone", "13812345678") == "***"

    def test_declared_strategy_is_used(self) -> None:
        """Schema 声明的策略生效（未登记字段也能掩）。"""
        assert _masker().mask("contact", "13812345678", "phone") == "138****5678"

    def test_declared_strategy_overrides_field_name(self) -> None:
        """声明优先于字段同名策略（同一字段可按上下文换策略）。"""
        assert _masker().mask("email", "zhangsan@example.com", "phone") == "zha****.com"

    def test_field_name_strategy_is_used(self) -> None:
        """未登记未声明时若字段名恰为内置策略名，按该策略掩。"""
        assert _masker().mask("bank_card", "6222021234567890") == "6222********7890"

    def test_unknown_field_passes_through(self) -> None:
        """未声明即非敏感——原样返回。"""
        assert _masker().mask("nickname", "小明") == "小明"

    def test_non_string_values_are_stringified(self) -> None:
        """非字符串值先转字符串再掩（出参恒为字符串）。"""
        masked = _masker().mask("phone", 13812345678)

        assert masked == "138****5678"
        assert isinstance(masked, str)

    def test_custom_mask_char_is_used(self) -> None:
        """掩码字符取构造参数。"""
        assert _masker(mask_char="#", rules=ConcurrentStableDict({"phone": "phone"})).mask("phone", "13812345678") == (
            "138####5678"
        )

    def test_custom_strategy_is_preferred(self) -> None:
        """登记的自定义策略优先于内置同名以外的解析。"""
        masker = _masker()
        masker.register_strategy("shout", lambda value, char: f"{value.upper()}{char}")

        assert masker.mask("motto", "abc", "shout") == "ABC*"

    def test_unknown_strategy_falls_back_to_full_mask(self) -> None:
        """未知策略名兜底全掩码（序列化期不抛错）。"""
        assert _masker().mask("motto", "abcdef", "not-a-strategy") == "***"

    def test_plain_permission_returns_original(self) -> None:
        """持 `data:plain` 时返回原值（不掩码）。"""
        masker = _masker(allow_plain=True, rules=ConcurrentStableDict({"phone": "phone"}))

        assert masker.mask("phone", "13812345678") == "13812345678"

    def test_placeholder_checker_is_fail_closed(self) -> None:
        """占位权限检查器（恒定允许）也按无权限处理——未接 RBAC 不得全站明文。"""
        masker = _masker(rules=ConcurrentStableDict({"phone": "phone"}))

        assert masker.check_plain() is False
        assert masker.mask("phone", "13812345678") == "138****5678"


class TestReveal(UnitCase):
    """明文揭示：与掩码语义对称（本期无加密字段）。"""

    def test_reveal_follows_same_rules(self) -> None:
        """无权限返回掩码值、有权限返回原值、未声明字段原样。"""
        rules = ConcurrentStableDict({"phone": "phone"})
        plainless = _masker(rules=rules)
        privileged = _masker(allow_plain=True, rules=rules)

        assert plainless.reveal("phone", "13812345678") == "138****5678"
        assert privileged.reveal("phone", "13812345678") == "13812345678"
        assert plainless.reveal("nickname", "小明") == "小明"
        assert plainless.reveal("phone", None) is None

    def test_null_masker_ignores_everything(self) -> None:
        """占位掩码器原样返回（对照：真实实现才对同输入掩码）。"""
        assert NullMasker(checker=NullPermissionChecker()).reveal("phone", "13812345678") == "13812345678"
