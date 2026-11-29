"""国际化规则校验与归一（Kiwi 2904）。

为什么钉住：语言标识与文案键是**跨端共用口径**（前端轻校验、后端强制）。三处最易出错：
① 语言标识比较一律大小写不敏感，但**落库取标准形态**——`zh-cn` 必须归一成 `zh-CN`，
   否则同一语言在库里出现两行、语言包互相覆盖不到；
② 文案键必须点分小写、至少两段（`common.confirm`），单段键会让「模块前缀」派生失效；
③ 文案值上限与前端 `MESSAGE_VALUE_MAX` 对齐，避免无界写入。
"""

from __future__ import annotations

import pytest

from bms_core.i18n.rules import (
    LOCALE_CODE_MAX,
    MESSAGE_KEY_MAX,
    MESSAGE_VALUE_MAX,
    is_locale_code_valid,
    is_message_key_valid,
    is_message_value_valid,
    message_module,
    normalize_locale,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2904)


class TestLocaleCodeValid(UnitCase):
    """语言标识格式校验。"""

    def test_accepts_ietf_forms(self) -> None:
        """标准形态与带脚本 / 区域子标签均合法。"""
        assert is_locale_code_valid("zh-CN") is True
        assert is_locale_code_valid("en") is True
        assert is_locale_code_valid("zh-Hant-TW") is True
        assert is_locale_code_valid("  ar-SA  ") is True

    def test_rejects_blank(self) -> None:
        """空串 / 纯空白非法。"""
        assert is_locale_code_valid("") is False
        assert is_locale_code_valid("   ") is False

    def test_rejects_too_long(self) -> None:
        """超长标识非法（列宽 16）。"""
        assert is_locale_code_valid("zh-" + "x" * LOCALE_CODE_MAX) is False

    def test_rejects_illegal_shape(self) -> None:
        """数字开头 / 非法分隔符非法。"""
        assert is_locale_code_valid("1zh") is False
        assert is_locale_code_valid("zh_CN") is False
        assert is_locale_code_valid("zh-CN-x") is False


class TestNormalizeLocale(UnitCase):
    """语言标识归一为标准形态。"""

    def test_lowercase_region_uppercased(self) -> None:
        """两位区域段转大写。"""
        assert normalize_locale("zh-cn") == "zh-CN"

    def test_script_segment_title_cased(self) -> None:
        """四位脚本段首字母大写、其余小写。"""
        assert normalize_locale("zh-hant-tw") == "zh-Hant-TW"

    def test_other_length_kept_as_is(self) -> None:
        """非两位 / 四位的子段原样保留。"""
        assert normalize_locale("zh-abc-CN") == "zh-abc-CN"

    def test_empty_parts_dropped(self) -> None:
        """连续分隔符产生的空段被丢弃。"""
        assert normalize_locale(" zh--cn ") == "zh-CN"

    def test_blank_returns_empty(self) -> None:
        """空串 / 纯空白回落空串。"""
        assert normalize_locale("") == ""
        assert normalize_locale("   ") == ""


class TestMessageKeyValid(UnitCase):
    """文案键校验。"""

    def test_accepts_dotted_lowercase(self) -> None:
        """点分小写、至少两段合法。"""
        assert is_message_key_valid("common.confirm") is True
        assert is_message_key_valid("error.44001") is True
        assert is_message_key_valid("module.page.field_1") is True

    def test_rejects_single_segment(self) -> None:
        """单段键非法（模块前缀无法派生）。"""
        assert is_message_key_valid("confirm") is False

    def test_rejects_uppercase_and_digit_first_segment(self) -> None:
        """首段大写 / 首段数字开头非法（后续段允许数字，如 `error.44001`）。"""
        assert is_message_key_valid("Common.confirm") is False
        assert is_message_key_valid("1common.confirm") is False
        assert is_message_key_valid("common.1confirm") is True

    def test_rejects_blank_and_too_long(self) -> None:
        """空串与超长非法。"""
        assert is_message_key_valid("") is False
        assert is_message_key_valid("a." + "b" * MESSAGE_KEY_MAX) is False


class TestMessageValueValid(UnitCase):
    """文案值校验（空串合法，表示该语言缺失）。"""

    def test_empty_is_valid(self) -> None:
        """空串合法（缺该语言文案）。"""
        assert is_message_value_valid("") is True
        assert is_message_value_valid("") is True

    def test_at_limit_is_valid(self) -> None:
        """恰好上限合法。"""
        assert is_message_value_valid("x" * MESSAGE_VALUE_MAX) is True

    def test_over_limit_is_invalid(self) -> None:
        """超上限非法。"""
        assert is_message_value_valid("x" * (MESSAGE_VALUE_MAX + 1)) is False


class TestMessageModule(UnitCase):
    """模块前缀派生（首段，不落列）。"""

    def test_takes_first_segment(self) -> None:
        """取首个点分段。"""
        assert message_module("module.page.field") == "module"
        assert message_module("common.confirm") == "common"

    def test_without_dot_returns_whole(self) -> None:
        """无点分时返回全串。"""
        assert message_module("confirm") == "confirm"
        assert message_module("") == ""
