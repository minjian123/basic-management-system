"""内置脱敏策略规格与掩码纯函数（Kiwi 2867）。

为什么钉住：这一层是脱敏的**唯一算法规格**——保留几位、掩几位、长度不足怎么退化，全靠它。退化的分寸
尤其要紧：短值若「保留前段」保留过多，等于没掩；邮箱若把本地部分整段回显，脱敏就形同虚设。日志 / 审计 /
导入导出都直接调这几个纯函数，口径必须逐条钉死。
"""

from __future__ import annotations

import pytest

from bms_core.masking.text import (
    BUILTIN_MASK_SPECS,
    DEFAULT_MASK_CHAR,
    EMAIL_MASK_STARS,
    EMAIL_STRATEGY,
    MaskSpec,
    apply_builtin_strategy,
    mask_edges,
    mask_email,
    mask_text,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2867)

_PHONE_SPEC = BUILTIN_MASK_SPECS["phone"]
_NAME_SPEC = BUILTIN_MASK_SPECS["name"]
_CUSTOM_SPEC = BUILTIN_MASK_SPECS["custom"]


class TestSpecs(UnitCase):
    """内置规格表：六条内置策略 + 邮箱特例。"""

    def test_spec_table(self) -> None:
        """规格表条目与取值（前段 / 后段 / 固定掩码字符数）。"""
        assert (DEFAULT_MASK_CHAR, EMAIL_STRATEGY, EMAIL_MASK_STARS) == ("*", "email", 3)
        assert list(BUILTIN_MASK_SPECS) == ["phone", "id_card", "bank_card", "name", "address", "custom"]
        assert (BUILTIN_MASK_SPECS["phone"].head, BUILTIN_MASK_SPECS["phone"].tail, _PHONE_SPEC.stars) == (3, 4, 4)
        assert (_CUSTOM_SPEC.head, _CUSTOM_SPEC.tail, _CUSTOM_SPEC.stars) == (0, 0, 3)

    def test_spec_is_value_object(self) -> None:
        """规格为值对象（按字段比较，可作映射值）。"""
        assert MaskSpec(head=1, tail=2, stars=3) == MaskSpec(head=1, tail=2, stars=3)
        assert MaskSpec(head=1, tail=2, stars=3) != MaskSpec(head=1, tail=2, stars=4)


class TestMaskEdges(UnitCase):
    """边缘掩码：长度充足保留首尾，长度不足退化为前段 + 掩码。"""

    def test_full_length_is_masked_in_middle(self) -> None:
        """足够长时保留前段与后段，中间固定掩码字符数。"""
        assert mask_edges("13812345678", _PHONE_SPEC) == "138****5678"
        assert mask_edges("6222021234567890", BUILTIN_MASK_SPECS["bank_card"]) == "6222********7890"

    def test_tail_zero_spec_keeps_no_suffix(self) -> None:
        """尾段为 0 的策略（姓名 / 地址）不保留后缀。"""
        assert mask_edges("张三丰", _NAME_SPEC) == "张*"
        assert mask_edges("北京市海淀区中关村大街1号", BUILTIN_MASK_SPECS["address"]) == "北京市海淀区***"

    def test_short_text_degrades_to_head_plus_mask(self) -> None:
        """长度不足时保留 `min(head, len-1)` 个前段字符（不通原值）。"""
        assert mask_edges("123", _PHONE_SPEC) == "12****"
        assert mask_edges("1", _PHONE_SPEC) == "****"
        assert mask_edges("", _PHONE_SPEC) == "****"

    def test_custom_char_is_used(self) -> None:
        """掩码字符可替换。"""
        assert mask_edges("13812345678", _PHONE_SPEC, "#") == "138####5678"
        assert mask_edges("abc", _CUSTOM_SPEC, "·") == "···"


class TestMaskEmail(UnitCase):
    """邮箱掩码：保留首字符与域名。"""

    def test_keeps_first_char_and_domain(self) -> None:
        """本地部分只留首字符，域名原样。"""
        assert mask_email("zhangsan@example.com") == "z***@example.com"

    def test_empty_local_part(self) -> None:
        """本地部分为空时只留域名。"""
        assert mask_email("@example.com") == "***@example.com"

    def test_without_at_sign_degrades(self) -> None:
        """无 `@` 时退化为「首字符 + 掩码」，长度不足退化为纯掩码。"""
        assert mask_email("noat") == "n***"
        assert mask_email("") == "***"
        assert mask_email("x") == "***"

    def test_custom_char_is_used(self) -> None:
        """掩码字符可替换，固定三位。"""
        assert mask_email("zhangsan@example.com", "#") == "z###@example.com"


class TestDispatch(UnitCase):
    """按策略名分派：邮箱特例 / 规格表 / 未知兜底。"""

    def test_email_strategy(self) -> None:
        """邮箱策略走专用分支。"""
        assert apply_builtin_strategy(EMAIL_STRATEGY, "zhangsan@example.com") == "z***@example.com"

    def test_spec_strategy(self) -> None:
        """规格表内的策略按规格掩码。"""
        assert apply_builtin_strategy("phone", "13812345678") == "138****5678"

    def test_unknown_strategy_falls_back_to_custom(self) -> None:
        """未知策略名兜底全掩码（不抛错）。"""
        assert apply_builtin_strategy("not-a-strategy", "abcdef") == "***"

    def test_custom_char_propagates(self) -> None:
        """掩码字符透传到两条分支。"""
        assert apply_builtin_strategy("phone", "13812345678", "#") == "138####5678"
        assert apply_builtin_strategy(EMAIL_STRATEGY, "a@b.cn", "#") == "a###@b.cn"


class TestMaskText(UnitCase):
    """单段文本掩码入口：消费方显式给策略，不做值探测。"""

    def test_default_strategy_is_full_mask(self) -> None:
        """缺省按 `custom` 全掩码。"""
        assert mask_text("任意文本") == "***"

    def test_explicit_strategy(self) -> None:
        """显式策略按规格掩码。"""
        assert mask_text("13812345678", "phone") == "138****5678"

    def test_unknown_strategy_falls_back(self) -> None:
        """未知策略同样兜底全掩码。"""
        assert mask_text("abcdef", "nope") == "***"

    def test_custom_char(self) -> None:
        """掩码字符为关键字参数。"""
        assert mask_text("13812345678", "phone", mask_char="#") == "138####5678"
