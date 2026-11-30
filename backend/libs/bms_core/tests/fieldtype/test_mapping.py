"""自建字段跨四库类型映射（Kiwi 3017）。

为什么钉住：自建字段的物理列类型由本表唯一决定——映射错一处（如把 `number` 映射成 int）会让金额精度
在入库时被静默截断；白名单外类型必须显式报未找到，而不是回落某个默认类型建出一列错列。
"""

from __future__ import annotations

import pytest
from sqlalchemy import DateTime, Numeric, SmallInteger, String, Text

from bms_core.core.exceptions import NotFoundError
from bms_core.fieldtype.mapping import (
    EXT_FIELD_TYPE_KEYS,
    EXT_FIELD_TYPE_LABELS,
    ext_column_type,
    ext_column_type_name,
    is_ext_field_type,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3017)


class TestWhitelist(UnitCase):
    """自建字段类型白名单与中文名。"""

    def test_keys_and_order(self) -> None:
        """八个类型按设计器顺序排列（富文本不放开）。"""
        assert tuple(EXT_FIELD_TYPE_KEYS) == (
            "text",
            "longtext",
            "number",
            "datetime",
            "option",
            "option_multi",
            "switch",
            "file",
        )

    def test_labels_cover_all_keys(self) -> None:
        """中文名与白名单一一对应。"""
        assert set(EXT_FIELD_TYPE_LABELS) == set(EXT_FIELD_TYPE_KEYS)
        assert EXT_FIELD_TYPE_LABELS.get("number") == "数字"

    def test_is_ext_field_type(self) -> None:
        """白名单判定（含白名单外）。"""
        assert is_ext_field_type("number") is True
        assert is_ext_field_type("rich_text") is False


class TestColumnType(UnitCase):
    """类型实例：四库同构口径的自然差异交给 SQLAlchemy 编译。"""

    def test_text_and_file_are_varchar_255(self) -> None:
        """文本与文件都是 VARCHAR(255)。"""
        for key in ("text", "file"):
            instance = ext_column_type(key)

            assert isinstance(instance, String)
            assert instance.length == 255

    def test_longtext_and_option_multi_are_text(self) -> None:
        """长文本与多选都是 TEXT（四库统一大文本）。"""
        assert isinstance(ext_column_type("longtext"), Text)
        assert isinstance(ext_column_type("option_multi"), Text)

    def test_number_is_numeric_18_4(self) -> None:
        """数字是 DECIMAL(18,4)（金额精度口径）。"""
        instance = ext_column_type("number")

        assert isinstance(instance, Numeric)
        assert (instance.precision, instance.scale) == (18, 4)

    def test_datetime_and_switch_types(self) -> None:
        """日期时间是 DATETIME，开关是 SMALLINT。"""
        assert isinstance(ext_column_type("datetime"), DateTime)
        assert isinstance(ext_column_type("switch"), SmallInteger)

    def test_option_is_varchar_64(self) -> None:
        """选项集单选是 VARCHAR(64)。"""
        instance = ext_column_type("option")

        assert isinstance(instance, String)
        assert instance.length == 64

    def test_instances_are_not_shared(self) -> None:
        """每次取新实例（SQLAlchemy 类型对象不宜跨列共享）。"""
        assert ext_column_type("text") is not ext_column_type("text")

    def test_unknown_type_raises_not_found(self) -> None:
        """白名单外抛未找到（10002），不回落默认类型。"""
        with pytest.raises(NotFoundError) as exc:
            ext_column_type("rich_text")

        assert exc.value.code == 10002


class TestLogicalTypeName(UnitCase):
    """逻辑类型名：文档登记与错误提示用，不参与 DDL。"""

    def test_names_for_all_keys(self) -> None:
        """八个类型的逻辑名固定。"""
        assert ext_column_type_name("text") == "VARCHAR(255)"
        assert ext_column_type_name("longtext") == "TEXT"
        assert ext_column_type_name("number") == "DECIMAL(18,4)"
        assert ext_column_type_name("datetime") == "TIMESTAMP"
        assert ext_column_type_name("option") == "VARCHAR(64)"
        assert ext_column_type_name("option_multi") == "TEXT"
        assert ext_column_type_name("switch") == "SMALLINT"
        assert ext_column_type_name("file") == "VARCHAR(255)"

    def test_unknown_type_raises_not_found(self) -> None:
        """白名单外抛未找到（10002）。"""
        with pytest.raises(NotFoundError) as exc:
            ext_column_type_name("rich_text")

        assert "不在白名单" in str(exc.value)
