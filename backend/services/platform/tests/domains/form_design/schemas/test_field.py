"""自建字段请求响应契约（Kiwi 3175）：必填、长度边界、可选性与主键字符串化。

契约用例只校验模型口径（不涉库）：新建触发建列的请求项、编辑的全可选语义、响应项的多语言
文案与雪花主键字符串化。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.form_design.schemas.field import (
    ExtFieldCreateRequest,
    ExtFieldItem,
    ExtFieldListResponse,
    ExtFieldUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3175)

_FORM_CODE = "ns_form"
_FIELD = {
    "form_code": _FORM_CODE,
    "field_key": "ext_a",
    "name": "自建字段",
    "type": "text",
}


class TestExtFieldCreateRequest(PlatformUnitCase):
    """新建自建字段请求。"""

    async def test_defaults(self) -> None:
        """选项集缺省无、排序缺省 0。"""
        request = ExtFieldCreateRequest.model_validate(_FIELD)

        assert request.option_set_key is None
        assert request.sort == 0

    async def test_required_fields(self) -> None:
        """表单标识 / 字段键 / 名称 / 类型四项必填。"""
        for missing in ("form_code", "field_key", "name", "type"):
            values = dict(_FIELD)
            del values[missing]
            with pytest.raises(ValidationError):
                ExtFieldCreateRequest.model_validate(values)

    async def test_length_bounds(self) -> None:
        """标识类最长 64、名称最长 128、类型最长 32；空串一律拒收。"""
        assert ExtFieldCreateRequest.model_validate({**_FIELD, "form_code": "a" * 64}).form_code == "a" * 64
        with pytest.raises(ValidationError):
            ExtFieldCreateRequest.model_validate({**_FIELD, "form_code": "a" * 65})
        with pytest.raises(ValidationError):
            ExtFieldCreateRequest.model_validate({**_FIELD, "name": "名" * 129})
        with pytest.raises(ValidationError):
            ExtFieldCreateRequest.model_validate({**_FIELD, "type": "t" * 33})
        with pytest.raises(ValidationError):
            ExtFieldCreateRequest.model_validate({**_FIELD, "field_key": ""})


class TestExtFieldUpdateRequest(PlatformUnitCase):
    """编辑自建字段请求（全可选）。"""

    async def test_all_fields_optional(self) -> None:
        """五项全可缺省（None 表示不改）。"""
        request = ExtFieldUpdateRequest()

        assert (request.name, request.status, request.option_set_key, request.sort) == (None, None, None, None)

    async def test_only_provided_keys_recorded(self) -> None:
        """`model_fields_set` 只含显式提供的键（服务层据此判定「改不改」）。"""
        request = ExtFieldUpdateRequest.model_validate({"status": "disabled"})

        assert request.model_fields_set == {"status"}

    async def test_length_bounds(self) -> None:
        """名称 / 状态 / 选项集标识超长拒收。"""
        with pytest.raises(ValidationError):
            ExtFieldUpdateRequest.model_validate({"name": "名" * 129})
        with pytest.raises(ValidationError):
            ExtFieldUpdateRequest.model_validate({"status": "s" * 17})
        with pytest.raises(ValidationError):
            ExtFieldUpdateRequest.model_validate({"option_set_key": "o" * 129})


class TestExtFieldItemAndList(PlatformUnitCase):
    """响应项与清单响应。"""

    async def test_item_stringifies_id_and_defaults(self) -> None:
        """雪花主键字符串化输出，选项集缺省无、多语言缺省空。"""
        item = ExtFieldItem(
            id=1234567890123456789,
            form_code=_FORM_CODE,
            field_key="ext_a",
            name="自建字段",
            type="text",
            column_name="ext_ext_a",
            table_name="sys_role",
            ddl_status="pending",
            sort=2,
            status="enabled",
        )

        assert str(item.id) == "1234567890123456789"
        assert item.option_set_key is None
        assert isinstance(item.names, ConcurrentStableDict)
        assert not item.names

    async def test_item_requires_physical_columns(self) -> None:
        """物理列名 / 表名 / 建列状态必填（前端据此标记不可拖入）。"""
        values = {
            "id": 1,
            "form_code": _FORM_CODE,
            "field_key": "ext_a",
            "name": "自建字段",
            "type": "text",
            "column_name": "ext_ext_a",
            "table_name": "sys_role",
            "ddl_status": "active",
            "sort": 0,
            "status": "enabled",
        }
        for missing in ("column_name", "table_name", "ddl_status"):
            broken = dict(values)
            del broken[missing]
            with pytest.raises(ValidationError):
                ExtFieldItem.model_validate(broken)

    async def test_list_response_defaults_empty(self) -> None:
        """清单缺省为空集合（表单下无自建字段）。"""
        response = ExtFieldListResponse()

        assert isinstance(response.items, ConcurrentStableList)
        assert not response.items
