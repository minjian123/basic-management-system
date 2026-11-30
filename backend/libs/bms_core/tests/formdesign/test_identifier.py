"""表单定制标识符白名单与列名派生（Kiwi 3009）。

为什么钉住：表名 / 列名不是参数、只能进 DDL 文本，本模块是「非法标识根本到不了编译层」的唯一收窄点；
放宽一处就等于把运行期拼接的口子重新打开（SQL 注入与跨方言引号差异都从这里进）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ParamError
from bms_core.formdesign.identifier import (
    COLUMN_NAME_MAX_LENGTH,
    COLUMN_NAME_PATTERN,
    EXT_COLUMN_PREFIX,
    FIELD_KEY_MAX_LENGTH,
    FIELD_KEY_PATTERN,
    SQL_RESERVED_WORDS,
    TABLE_NAME_PATTERN,
    derive_column_name,
    normalize_field_key,
    validate_column_name,
    validate_field_key,
    validate_table_name,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3009)


class TestConstants(UnitCase):
    """白名单形态与长度上限。"""

    def test_patterns_and_limits(self) -> None:
        """三类形态、前缀与上限固定（派生列名 `ext_` + 60 与列名上限 64 对齐）。"""
        assert FIELD_KEY_PATTERN == r"^[a-z][a-z0-9_]{0,59}$"
        assert COLUMN_NAME_PATTERN == r"^ext_[a-z][a-z0-9_]{0,59}$"
        assert TABLE_NAME_PATTERN == r"^[a-z][a-z0-9_]{0,63}$"
        assert EXT_COLUMN_PREFIX == "ext_"
        assert FIELD_KEY_MAX_LENGTH == 60
        assert COLUMN_NAME_MAX_LENGTH == 64

    def test_reserved_words_cover_dialect_traps(self) -> None:
        """保留字集合覆盖各方言需引号包裹的高频词。"""
        assert {"user", "value", "table", "key", "select"} <= set(SQL_RESERVED_WORDS)
        assert "ext_user" not in SQL_RESERVED_WORDS


class TestDeriveColumnName(UnitCase):
    """列名派生：与前端 `extColumnName` 同算法。"""

    def test_lowercases_and_prefixes(self) -> None:
        """大写转小写并加 `ext_` 前缀。"""
        assert derive_column_name("OrderNo") == "ext_orderno"

    def test_normalizes_spaces_and_repeated_underscores(self) -> None:
        """空格与非字母数字转下划线，连续下划线合并、首尾下划线剥离。"""
        assert derive_column_name("  hello  world  ") == "ext_hello_world"
        assert derive_column_name("a__b") == "ext_a_b"
        assert derive_column_name("__x__") == "ext_x"

    def test_empty_input_degrades_to_prefix_only(self) -> None:
        """全空白输入只留前缀（非法形态交由 `validate_field_key` 拦截）。"""
        assert derive_column_name("   ") == "ext_"


class TestNormalizeFieldKey(UnitCase):
    """字段键归一：去空白 + 小写。"""

    def test_strips_and_lowercases(self) -> None:
        """文本两侧空白剥离、大写归一。"""
        assert normalize_field_key("  UserName ") == "username"


class TestValidateFieldKey(UnitCase):
    """字段键校验：形态 + 保留字。"""

    def test_accepts_whitelisted_shape(self) -> None:
        """合法形态返回归一值。"""
        assert validate_field_key("Valid_Key1") == "valid_key1"

    def test_accepts_max_length(self) -> None:
        """上限内最长合法键通过。"""
        key = "a" + "b" * (FIELD_KEY_MAX_LENGTH - 1)

        assert validate_field_key(key) == key

    def test_rejects_illegal_shape(self) -> None:
        """数字开头 / 大写字母外的符号 / 超长一律拒（10001）。"""
        for bad in ("1abc", "a-b", "a b", "a" * (FIELD_KEY_MAX_LENGTH + 1)):
            with pytest.raises(ParamError) as exc:
                validate_field_key(bad)

            assert exc.value.code == 10001

    def test_rejects_reserved_word(self) -> None:
        """SQL 保留字拒收（避免 DDL 引号包裹的跨方言差异）。"""
        with pytest.raises(ParamError) as exc:
            validate_field_key("Select")

        assert "保留字" in str(exc.value)


class TestValidateColumnName(UnitCase):
    """物理列名校验：`ext_` 前缀 + 保留字。"""

    def test_accepts_whitelisted_shape(self) -> None:
        """合法列名返回归一值。"""
        assert validate_column_name(" EXT_Amount ") == "ext_amount"

    def test_rejects_missing_prefix(self) -> None:
        """缺 `ext_` 前缀拒收。"""
        with pytest.raises(ParamError) as exc:
            validate_column_name("amount")

        assert exc.value.code == 10001

    def test_rejects_reserved_word_after_prefix(self) -> None:
        """去前缀后命中保留字拒收。"""
        with pytest.raises(ParamError) as exc:
            validate_column_name("ext_user")

        assert "保留字" in str(exc.value)


class TestValidateTableName(UnitCase):
    """物理表名校验：平台 / 产品前缀的单数 snake_case。"""

    def test_accepts_whitelisted_shape(self) -> None:
        """合法表名返回归一值。"""
        assert validate_table_name(" Biz_Order ") == "biz_order"

    def test_rejects_illegal_shape(self) -> None:
        """数字开头 / 超长 / 非法字符 / 保留字不额外限制（表名只判形态）拒收。"""
        for bad in ("1biz", "biz-order", "a" * 65):
            with pytest.raises(ParamError) as exc:
                validate_table_name(bad)

            assert exc.value.code == 10001
