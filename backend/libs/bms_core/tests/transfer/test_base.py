"""导入导出列定义契约（Kiwi 2835）：通用列值类型白名单与列定义默认口径。

为什么钉住：列定义是导入模板、通用行校验与导出写出的共同输入——值类型写错会让导入把数字静默
当文本（`int` 校验永不成立）；可选值集合若被所有列共用同一实例，一处登记会污染其它列。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import COLUMN_VALUE_TYPES, ColumnSpec

pytestmark = pytest.mark.kiwi_id(2835)


class TestColumnValueTypes(UnitCase):
    """通用列值类型白名单。"""

    def test_six_types_in_fixed_order(self) -> None:
        """六类值类型按固定顺序暴露，且为不可变集合。"""
        assert isinstance(COLUMN_VALUE_TYPES, ConcurrentStableFrozenList)
        assert list(COLUMN_VALUE_TYPES) == ["text", "int", "number", "bool", "date", "datetime"]


class TestColumnSpec(UnitCase):
    """列定义默认值与可选校验字段。"""

    def test_defaults_are_permissive(self) -> None:
        """默认：非必填 / 不限长度 / 文本类型 / 无正则 / 无可选值 / 无说明与示例。"""
        column = ColumnSpec(key="name", title="名称")

        assert (column.key, column.title) == ("name", "名称")
        assert column.required is False
        assert column.max_length is None
        assert column.value_type == "text"
        assert column.pattern is None
        assert list(column.choices) == []
        assert (column.note, column.example) == ("", "")

    def test_optional_validation_fields_are_kept(self) -> None:
        """可选校验字段按传入值保留（导入预检与模板说明消费）。"""
        column = ColumnSpec(
            key="phone",
            title="手机号",
            required=True,
            max_length=11,
            pattern=r"1\d{10}",
            choices=ConcurrentStableFrozenList(("是", "否")),
            note="填写说明",
            example="13800000000",
        )

        assert column.required is True
        assert column.max_length == 11
        assert column.pattern == r"1\d{10}"
        assert list(column.choices) == ["是", "否"]
        assert (column.note, column.example) == ("填写说明", "13800000000")

    def test_choices_factory_is_not_shared(self) -> None:
        """可选值默认工厂每实例独立（一列登记不影响另一列）。"""
        first = ColumnSpec(key="a", title="A")
        second = ColumnSpec(key="b", title="B")

        assert first.choices is not second.choices

    def test_column_is_frozen(self) -> None:
        """列定义不可变（构建期定义，运行期不得改写）。"""
        column = ColumnSpec(key="a", title="A")

        assert dataclasses.fields(column)[0].name == "key"
        with pytest.raises(dataclasses.FrozenInstanceError):
            column.__setattr__("title", "B")
