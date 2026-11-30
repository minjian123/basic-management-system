"""字段类型注册表占位实现（Kiwi 3018）。

为什么钉住：缺省 `null` 注册表的语义是「不校验类型、不映射物理类型」——固定返回占位列类型是为了让
未接真实实现的部署仍能建列启动；一旦它开始报未找到或自行推断类型，缺省部署会在建表期直接失败。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConflictError
from bms_core.fieldtype.base import NULL_COLUMN_TYPE, BaseFieldType
from bms_core.fieldtype.null import NullFieldTypeRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3018)


class _CaseFieldType(BaseFieldType):
    """用例内的字段类型（只为验证占位注册表的登记语义）。"""

    auto_register = False

    @property
    def key(self) -> str:
        """类型标识。

        Returns:
            str: 固定键。
        """
        return "case_type"

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 固定说明。
        """
        return "用例字段类型"

    def validate(
        self, value: object, *, options: ConcurrentStableDict[str, object] | None = None
    ) -> ConcurrentStableList[str]:
        """固定通过（占位注册表不调用它）。

        Args:
            value: 字段值。
            options: 字段选项。

        Returns:
            ConcurrentStableList[str]: 空违规清单。
        """
        del value, options

        return ConcurrentStableList(())

    def render_metadata(self) -> ConcurrentStableDict[str, object]:
        """渲染元数据。

        Returns:
            ConcurrentStableDict[str, object]: 空元数据。
        """
        return ConcurrentStableDict()

    def column_type(self, dialect: str) -> str:
        """占位注册表不调用此实现。

        Args:
            dialect: 方言。

        Returns:
            str: 固定类型。
        """
        return dialect


class TestNullRegistryValidate(UnitCase):
    """占位注册表：恒定通过、固定列类型。"""

    def test_validate_always_passes(self) -> None:
        """任意类型名 / 任意值 / 任意选项均通过（不查登记表）。"""
        registry = NullFieldTypeRegistry()

        assert list(registry.validate("ghost", object(), options=ConcurrentStableDict({"a": 1}))) == []

    def test_column_type_is_placeholder(self) -> None:
        """列类型固定返回占位类型（不按方言映射）。"""
        registry = NullFieldTypeRegistry()

        assert registry.column_type("ghost", "dm") == NULL_COLUMN_TYPE


class TestNullRegistryRegistration(UnitCase):
    """登记与解析继承公共实现：唯一性拒重。"""

    def test_register_and_get(self) -> None:
        """登记后可按类型键取回，键序列保序。"""
        registry = NullFieldTypeRegistry()
        provider = _CaseFieldType()
        registry.register(provider)

        assert registry.get("case_type") is provider
        assert list(registry.keys()) == ["case_type"]

    def test_duplicate_registration_is_rejected(self) -> None:
        """重复登记拒重（10003），占位实现不放松唯一性。"""
        registry = NullFieldTypeRegistry()
        registry.register(_CaseFieldType())

        with pytest.raises(ConflictError) as exc:
            registry.register(_CaseFieldType())

        assert exc.value.code == 10003
