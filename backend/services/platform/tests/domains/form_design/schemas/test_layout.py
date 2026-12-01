"""表单布局与字段属性契约（Kiwi 3176）：层级请求、整份覆盖清单、列示响应与告警。

契约用例只校验模型口径（不涉库）：保存请求的层级 / 角色占位语义、属性清单的整份覆盖语义
（空列表即清空）、三层列示响应与告警默认值、雪花主键字符串化。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.form_design.schemas.layout import (
    FieldAttrItem,
    FieldAttrRow,
    FieldAttrSaveRequest,
    LayoutLevelRow,
    LayoutListResponse,
    LayoutSaveRequest,
    LayoutSaveResult,
    LayoutWarning,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3176)


class TestSaveRequests(PlatformUnitCase):
    """保存布局 / 属性的请求口径。"""

    async def test_layout_request_defaults(self) -> None:
        """角色主键缺省 0（非角色层级）、布局配置缺省空集合。"""
        request = LayoutSaveRequest(form_code="ns_form", scope="tenant")

        assert request.role_id == 0
        assert isinstance(request.layout_config, ConcurrentStableDict)
        assert not request.layout_config

    async def test_layout_request_requires_code_and_scope(self) -> None:
        """表单标识与层级必填。"""
        with pytest.raises(ValidationError):
            LayoutSaveRequest.model_validate({"scope": "tenant"})
        with pytest.raises(ValidationError):
            LayoutSaveRequest.model_validate({"form_code": "ns_form"})

    async def test_layout_request_length_bounds(self) -> None:
        """表单标识最长 64、层级最长 16。"""
        with pytest.raises(ValidationError):
            LayoutSaveRequest.model_validate({"form_code": "a" * 65, "scope": "tenant"})
        with pytest.raises(ValidationError):
            LayoutSaveRequest.model_validate({"form_code": "ns_form", "scope": "s" * 17})

    async def test_attr_request_fields_default_empty(self) -> None:
        """属性清单缺省为空（空列表即清空该层属性）。"""
        request = FieldAttrSaveRequest(form_code="ns_form", scope="role", role_id=5)

        assert isinstance(request.fields, ConcurrentStableList)
        assert not request.fields
        assert request.role_id == 5

    async def test_attr_item_requires_key_and_type(self) -> None:
        """字段键与字段类型必填（枚举类型必配选项集由服务层校验）。"""
        item = FieldAttrItem(field_key="name", field_type="input")

        assert isinstance(item.attrs, ConcurrentStableDict)
        with pytest.raises(ValidationError):
            FieldAttrItem.model_validate({"field_type": "input"})
        with pytest.raises(ValidationError):
            FieldAttrItem.model_validate({"field_key": "name"})


class TestRowsAndResults(PlatformUnitCase):
    """列示响应行与保存结果。"""

    async def test_layout_row_stringifies_ids(self) -> None:
        """布局行主键与角色主键一律字符串化。"""
        row = LayoutLevelRow(
            id=1234567890123456789,
            form_code="ns_form",
            scope="role",
            role_id=987654321098765432,
            status="enabled",
        )

        assert str(row.id) == "1234567890123456789"
        assert str(row.role_id) == "987654321098765432"
        assert not row.layout_config

    async def test_attr_row_carries_attrs(self) -> None:
        """属性行带出归一后的属性字典与字段键。"""
        row = FieldAttrRow(
            id=1,
            form_code="ns_form",
            scope="tenant",
            role_id=0,
            field_key="name",
            attrs=ConcurrentStableDict({"required": True}),
        )

        assert dict(row.attrs) == {"required": True}
        assert row.field_key == "name"

    async def test_warning_defaults(self) -> None:
        """告警项的字段键 / 分区键可空、说明缺省空串，种类必填。"""
        warning = LayoutWarning(kind="unknown-field")

        assert (warning.field_key, warning.section_key, warning.message) == (None, None, "")
        with pytest.raises(ValidationError):
            LayoutWarning.model_validate({})

    async def test_save_result_defaults(self) -> None:
        """保存结果告警缺省空，`applied` 与主键必填。"""
        result = LayoutSaveResult(id=0, scope="tenant", role_id=0, applied=True)

        assert isinstance(result.warnings, ConcurrentStableList)
        assert not result.warnings
        with pytest.raises(ValidationError):
            LayoutSaveResult.model_validate({"id": 0, "scope": "tenant", "role_id": 0})

    async def test_list_response_defaults_empty(self) -> None:
        """三层列示响应四个集合字段缺省为空（未配置任何层级）。"""
        response = LayoutListResponse()

        for name in ("layouts", "attrs", "warnings", "levels"):
            value = getattr(response, name)
            assert isinstance(value, ConcurrentStableList)
            assert not value
