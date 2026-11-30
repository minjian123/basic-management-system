"""内建字段类型注册表与数据驱动提供者（Kiwi 3016）。

为什么钉住：内建类型清单决定「页面能选哪些字段类型、列怎么建」，草稿期的键（`select` / `multi_select`）
已废弃且不保留别名——清单漂移会让存量表单字段落不到实现上，建列也就无声失败。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConflictError
from bms_core.fieldtype import local as fieldtype_local
from bms_core.fieldtype.local import (
    OPTION_DROPDOWN_WIDGET,
    OPTION_MULTI_DROPDOWN_WIDGET,
    LocalFieldTypeRegistry,
    SimpleFieldType,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3016)

_EXPECTED_KEYS = (
    "text",
    "longtext",
    "number",
    "datetime",
    "option",
    "option_multi",
    "switch",
    "file",
    "dict",
    "dict_multi",
)


def _type_of(key: str) -> SimpleFieldType:
    """按类型键取用例构造的提供者（只造需要的那一个，避免依赖清单顺序）。"""
    for provider in fieldtype_local.builtin_field_types():
        if provider.key == key:
            return provider

    raise LookupError(key)


class TestBuiltinFieldTypes(UnitCase):
    """内建类型清单与控件口径。"""

    def test_builtin_keys_and_widgets(self) -> None:
        """十个内建类型齐全，废弃旧名不再注册。"""
        types = fieldtype_local.builtin_field_types()

        assert tuple(provider.key for provider in types) == _EXPECTED_KEYS
        assert "select" not in _EXPECTED_KEYS
        assert [provider.render_metadata()["widget"] for provider in types] == [
            "text",
            "textarea",
            "number",
            "datetime",
            "radio",
            "checkbox",
            "switch",
            "file",
            "dict_select",
            "dict_multi",
        ]

    def test_column_types(self) -> None:
        """列类型按内建口径（字典字段列 bigint / text，枚举列 varchar / text）。"""
        assert _type_of("text").column_type("mysql") == "varchar(255)"
        assert _type_of("longtext").column_type("mysql") == "text"
        assert _type_of("number").column_type("mysql") == "int"
        assert _type_of("datetime").column_type("mysql") == "datetime"
        assert _type_of("option").column_type("mysql") == "varchar(64)"
        assert _type_of("option_multi").column_type("mysql") == "text"
        assert _type_of("switch").column_type("mysql") == "smallint"
        assert _type_of("file").column_type("mysql") == "text"
        assert _type_of("dict").column_type("mysql") == "bigint"
        assert _type_of("dict_multi").column_type("mysql") == "text"

    def test_multi_flag(self) -> None:
        """多值标记只落在 option_multi / dict_multi。"""
        assert _type_of("option_multi").render_metadata()["multiple"] is True
        assert _type_of("dict_multi").render_metadata()["multiple"] is True
        assert _type_of("option").render_metadata()["multiple"] is False

    def test_widget_semantic_keys(self) -> None:
        """下拉形态语义键供字段属性层使用，内建类型不产出。"""
        assert OPTION_DROPDOWN_WIDGET == "dropdown"
        assert OPTION_MULTI_DROPDOWN_WIDGET == "dropdown-multi"
        widgets = ConcurrentStableList(
            provider.render_metadata()["widget"] for provider in fieldtype_local.builtin_field_types()
        )
        assert OPTION_DROPDOWN_WIDGET not in widgets


class TestSimpleFieldTypeDescribe(UnitCase):
    """数据驱动提供者的元信息。"""

    def test_describe_mentions_key_and_widget(self) -> None:
        """描述含类型键与控件键，便于清单排障。"""
        assert _type_of("dict").describe() == "字段类型 dict（dict_select）"


class TestSimpleFieldTypeValidate(UnitCase):
    """类型级校验：空值放行，其余按类型判定。"""

    def test_empty_values_pass(self) -> None:
        """None 与空串放行（必填由字段规则承载）。"""
        assert list(_type_of("number").validate(None)) == []
        assert list(_type_of("number").validate("")) == []

    def test_text_and_string_require_str(self) -> None:
        """文本类与字符串类都要求字符串。"""
        assert list(_type_of("text").validate("abc")) == []
        assert list(_type_of("longtext").validate("abc")) == []
        assert list(_type_of("text").validate(5)) == ["text 需要文本值"]
        assert list(_type_of("datetime").validate(5)) == ["datetime 需要字符串值"]

    def test_number_requires_numeric_and_rejects_bool(self) -> None:
        """数值类型接受 int / float，布尔与字符串一律拒。"""
        assert list(_type_of("number").validate(1)) == []
        assert list(_type_of("number").validate(1.5)) == []
        assert list(_type_of("number").validate(True)) == ["number 需要数值"]
        assert list(_type_of("number").validate("1")) == ["number 需要数值"]

    def test_switch_requires_bool(self) -> None:
        """开关类型只接受布尔。"""
        assert list(_type_of("switch").validate(True)) == []
        assert list(_type_of("switch").validate(1)) == ["switch 需要布尔值"]

    def test_option_multi_requires_string_list(self) -> None:
        """多选类型要求字符串数组（元素逐个判定）。"""
        assert list(_type_of("option_multi").validate(["a", "b"])) == []
        assert list(_type_of("option_multi").validate("a")) == ["option_multi 需要字符串数组"]
        assert list(_type_of("option_multi").validate(["a", 1])) == ["option_multi 数组元素需为字符串"]

    def test_dict_requires_positive_int_id(self) -> None:
        """字典类型要求正整数条目 id。"""
        assert list(_type_of("dict").validate(3)) == []
        assert list(_type_of("dict").validate(0)) == ["dict 需要正整数 id"]
        assert list(_type_of("dict").validate(True)) == ["dict 需要正整数 id"]
        assert list(_type_of("dict").validate("3")) == ["dict 需要正整数 id"]

    def test_dict_multi_requires_positive_id_list(self) -> None:
        """字典多选要求 id 数组（元素逐个判定）。"""
        assert list(_type_of("dict_multi").validate([1, 2])) == []
        assert list(_type_of("dict_multi").validate(1)) == ["dict_multi 需要 id 数组"]
        assert list(_type_of("dict_multi").validate([1, -1])) == ["dict_multi 数组元素需为正整数 id"]
        assert list(_type_of("dict_multi").validate([True])) == ["dict_multi 数组元素需为正整数 id"]

    def test_unknown_kind_passes(self) -> None:
        """未登记的校验类别宽松放行（新增类型先接清单再接校验）。"""
        provider = SimpleFieldType(key="future", widget="future", kind="future_kind")

        assert list(provider.validate("anything")) == []


class TestLocalRegistry(UnitCase):
    """内建注册表：随构造注册、重复登记拒重。"""

    def test_builtin_types_are_registered(self) -> None:
        """构造即装入全部内建类型，按注册顺序可枚举。"""
        registry = LocalFieldTypeRegistry()

        assert tuple(registry.keys()) == _EXPECTED_KEYS
        assert registry.get("dict") is not None
        assert len(registry.values()) == len(_EXPECTED_KEYS)

    def test_duplicate_registration_is_rejected(self) -> None:
        """同类型重复登记拒重（10003），不静默覆盖。"""
        registry = LocalFieldTypeRegistry()

        with pytest.raises(ConflictError) as exc:
            registry.register(_type_of("text"))

        assert exc.value.code == 10003

    def test_aggregate_validate_and_column_type(self) -> None:
        """聚合入口按内建类型委托。"""
        registry = LocalFieldTypeRegistry()

        assert list(registry.validate("switch", False)) == []
        assert registry.column_type("dict", "postgresql") == "bigint"
        assert registry.get("missing") is None
