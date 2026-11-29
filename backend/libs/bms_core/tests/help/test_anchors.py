"""帮助锚点五段格式校验（Kiwi 2914）。

为什么钉住：`help_key` 是声明面与内容面的唯一连接键，本模块是它**唯一**的校验实现（元数据写接口
与装载助手都经它）。四处错了会让锚点「看似登记、实际解析不到」：
① 五段冒号式，右侧缺省段留空但**保留分隔符**（少个冒号整串就作废）；
② 各节点类型的非空段位置固定（菜单 1/2、表单 1/2/3、字段 1/2/3/4、按钮 1/2/3/5、动作码 1/5），
   非空段与形状不符即报 40211；
③ 动作码锚点产品段必须是 `platform`（全局动词兜底，不允许产品私有动作码锚点）；
④ 空串 / 纯空白归一为 `None`（= 未登记），不能存空串。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import MenuHelpKeyInvalidError
from bms_core.help.anchors import (
    ANCHOR_TABLES,
    HELP_KEY_MAX_LENGTH,
    HELP_KEY_MAX_SEGMENT_LENGTH,
    HELP_KEY_SEGMENT_NAMES,
    HelpAnchorKind,
    help_key_segment,
    help_key_segments,
    normalize_help_key,
    validate_help_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2914)

_MENU_KEY = "platform:user:::"
"""菜单锚点（1/2 非空）。"""

_FORM_KEY = "platform:user:form::"
"""表单锚点（1/2/3 非空）。"""

_FIELD_KEY = "platform:user:form:name:"
"""字段锚点（1/2/3/4 非空）。"""

_BUTTON_KEY = "platform:user:form::create"
"""按钮锚点（1/2/3/5 非空）。"""

_ACTION_KEY = "platform::::create"
"""动作码兜底锚点（1/5 非空）。"""


class TestNormalize(UnitCase):
    """归一：去空白，空值即未登记。"""

    def test_none_stays_none(self) -> None:
        """None 原样返回。"""
        assert normalize_help_key(None) is None

    def test_blank_becomes_none(self) -> None:
        """空串 / 纯空白归一为 None（不存空串）。"""
        assert normalize_help_key("") is None
        assert normalize_help_key("   ") is None

    def test_strips_surrounding_space(self) -> None:
        """首尾空白被去掉（分隔符结构不变）。"""
        assert normalize_help_key(f"  {_MENU_KEY}  ") == _MENU_KEY


class TestSegments(UnitCase):
    """拆分与按段取值。"""

    def test_split_keeps_empty_segments(self) -> None:
        """五段保留空段（下标即段位）。"""
        assert list(help_key_segments(_BUTTON_KEY)) == ["platform", "user", "form", "", "create"]

    def test_wrong_segment_count_raises(self) -> None:
        """段数不是五段即报错（40211）。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="段数"):
            help_key_segments("platform:user:form")
        with pytest.raises(MenuHelpKeyInvalidError, match="段数"):
            help_key_segments("platform:user:form::create:extra")

    def test_segment_returns_value_or_none(self) -> None:
        """取到段值；空段返回 None。"""
        assert help_key_segment(_BUTTON_KEY, 4) == "create"
        assert help_key_segment(_BUTTON_KEY, 3) is None
        assert help_key_segment(_MENU_KEY, 1) == "user"

    def test_segment_index_out_of_range(self) -> None:
        """段位越界报错（不只回落 None）。"""
        for index in (-1, 5):
            with pytest.raises(MenuHelpKeyInvalidError, match="段位越界"):
                help_key_segment(_MENU_KEY, index)


class TestValidateShapes(UnitCase):
    """形状校验：各节点类型的非空段位置。"""

    def test_valid_shapes(self) -> None:
        """五类节点类型的合法形态各自通过。"""
        assert validate_help_key(_MENU_KEY, kind=HelpAnchorKind.MENU) == _MENU_KEY
        assert validate_help_key(_FORM_KEY, kind=HelpAnchorKind.FORM) == _FORM_KEY
        assert validate_help_key(_FIELD_KEY, kind=HelpAnchorKind.FIELD) == _FIELD_KEY
        assert validate_help_key(_BUTTON_KEY, kind=HelpAnchorKind.BUTTON) == _BUTTON_KEY
        assert validate_help_key(_ACTION_KEY, kind=HelpAnchorKind.ACTION) == _ACTION_KEY

    def test_unregistered_returns_none(self) -> None:
        """未登记（空值）直接返回 None，不做格式校验。"""
        assert validate_help_key(None, kind=HelpAnchorKind.MENU) is None
        assert validate_help_key("   ", kind=HelpAnchorKind.MENU) is None

    def test_menu_shape_rejected_for_deeper_key(self) -> None:
        """菜单只允许 1/2 非空，字段形态被拒。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="形状非法"):
            validate_help_key(_FIELD_KEY, kind=HelpAnchorKind.MENU)

    def test_form_requires_third_segment(self) -> None:
        """表单要求第 3 段非空。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="形状非法"):
            validate_help_key(_MENU_KEY, kind=HelpAnchorKind.FORM)

    def test_field_requires_fourth_segment(self) -> None:
        """字段要求第 4 段非空。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="形状非法"):
            validate_help_key(_FORM_KEY, kind=HelpAnchorKind.FIELD)

    def test_button_requires_action_segment(self) -> None:
        """按钮要求第 5 段非空（且第 4 段留空）。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="形状非法"):
            validate_help_key(_FORM_KEY, kind=HelpAnchorKind.BUTTON)
        with pytest.raises(MenuHelpKeyInvalidError, match="形状非法"):
            validate_help_key(_FIELD_KEY, kind=HelpAnchorKind.BUTTON)


class TestValidateFormat(UnitCase):
    """格式校验：长度、字符集、产品段。"""

    def test_whole_key_too_long(self) -> None:
        """整串超 255 报错（各段自身未超 64）。"""
        segment = "a" * 63
        key = ":".join(("platform", segment, segment, segment, segment))

        assert len(key) > HELP_KEY_MAX_LENGTH
        with pytest.raises(MenuHelpKeyInvalidError, match="超长"):
            validate_help_key(key, kind=HelpAnchorKind.FIELD)

    def test_segment_too_long(self) -> None:
        """单段超 64 报错。"""
        key = f"platform:{'a' * (HELP_KEY_MAX_SEGMENT_LENGTH + 1)}:::"

        with pytest.raises(MenuHelpKeyInvalidError, match="段 module 超长"):
            validate_help_key(key, kind=HelpAnchorKind.MENU)

    def test_illegal_segment_charset(self) -> None:
        """大写 / 短横线 / 数字开头均非法。"""
        for segment in ("User", "user-name", "1user"):
            with pytest.raises(MenuHelpKeyInvalidError, match="格式非法"):
                validate_help_key(f"platform:{segment}:::", kind=HelpAnchorKind.MENU)

    def test_declaring_product_mismatch(self) -> None:
        """声明方产品段须与锚点首段一致。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="与声明方不一致"):
            validate_help_key(_MENU_KEY, kind=HelpAnchorKind.MENU, declaring_product="biz")

        assert validate_help_key(_MENU_KEY, kind=HelpAnchorKind.MENU, declaring_product="platform") == _MENU_KEY

    def test_action_key_must_be_platform(self) -> None:
        """动作码锚点首段必须是 platform。"""
        with pytest.raises(MenuHelpKeyInvalidError, match="产品段须为"):
            validate_help_key("biz::::create", kind=HelpAnchorKind.ACTION)


class TestAnchorTables(UnitCase):
    """节点类型 → 逻辑表名（唯一性读助手与覆盖率台账共用）。"""

    def test_tables_cover_all_kinds(self) -> None:
        """五类节点都有对应表名。"""
        assert dict(ANCHOR_TABLES) == {
            HelpAnchorKind.MENU: "sys_menu",
            HelpAnchorKind.FORM: "sys_form",
            HelpAnchorKind.FIELD: "sys_field",
            HelpAnchorKind.BUTTON: "sys_button",
            HelpAnchorKind.ACTION: "sys_action",
        }
        assert list(ANCHOR_TABLES) == list(HelpAnchorKind)

    def test_segment_names_length(self) -> None:
        """段名清单与段数一致。"""
        assert len(HELP_KEY_SEGMENT_NAMES) == 5
        assert len(ANCHOR_TABLES) == 5
