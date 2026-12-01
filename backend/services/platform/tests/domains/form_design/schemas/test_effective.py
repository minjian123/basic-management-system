"""表单生效布局与动态校验契约（Kiwi 3174）：默认值、必填与集合字段形态。

契约用例只校验模型口径（不涉库）：生效布局响应与前端 `LayoutEffective` 同形，字段权限标记只记
收窄项，校验结果通过时错误清单为空。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.form_design.schemas.effective import (
    EffectiveField,
    EffectiveFieldPermission,
    FormValidateRequest,
    FormValidateResponse,
    LayoutEffectiveResponse,
    OptionSetSnapshotModel,
    ValidateFieldError,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3174)


def _field(**overrides: object) -> EffectiveField:
    """构造一个最小生效字段项。

    Args:
        **overrides: 覆盖字段。

    Returns:
        EffectiveField: 生效字段项。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "key": "name",
            "label": "名称",
            "type": "input",
            "group": "platform",
            "sort": 1,
            "status": "active",
        }
    )
    for key, value in overrides.items():
        values.set(key, value)
    return EffectiveField.model_validate(values)


class TestEffectiveField(PlatformUnitCase):
    """生效字段项。"""

    async def test_defaults(self) -> None:
        """不可拖入缺省假、属性缺省空集合。"""
        field = _field()

        assert field.disabled is False
        assert isinstance(field.attrs, ConcurrentStableDict)
        assert not field.attrs

    async def test_required_fields(self) -> None:
        """键 / 名 / 类型 / 分组 / 排序 / 状态六项必填。"""
        for missing in ("key", "label", "type", "group", "sort", "status"):
            values = {
                "key": "name",
                "label": "名称",
                "type": "input",
                "group": "platform",
                "sort": 1,
                "status": "active",
            }
            del values[missing]
            with pytest.raises(ValidationError):
                EffectiveField.model_validate(values)

    async def test_permission_flags_default_open(self) -> None:
        """字段权限标记缺省全开（只有收窄项才出现）。"""
        permission = EffectiveFieldPermission()

        assert (permission.visible, permission.editable) == (True, True)


class TestOptionSetAndLayout(PlatformUnitCase):
    """选项集快照与生效布局响应。"""

    async def test_option_set_snapshot_defaults(self) -> None:
        """条目缺省为空集合，标识必填。"""
        snapshot = OptionSetSnapshotModel(option_set_key="status")

        assert isinstance(snapshot.items, ConcurrentStableList)
        assert not snapshot.items
        with pytest.raises(ValidationError):
            OptionSetSnapshotModel.model_validate({})

    async def test_layout_response_defaults(self) -> None:
        """布局 / 字段 / 选项集 / 权限标记缺省空集合，只读恒真。"""
        response = LayoutEffectiveResponse(level="role", source="empty", fallback=True)

        assert isinstance(response.layout, ConcurrentStableDict)
        assert isinstance(response.fields, ConcurrentStableList)
        assert isinstance(response.option_sets, ConcurrentStableList)
        assert isinstance(response.permissions, ConcurrentStableDict)
        assert response.readonly is True
        assert not response.fields

    async def test_layout_response_requires_source_and_fallback(self) -> None:
        """来源层级与回退标记必填（前端据此决定提示文案）。"""
        with pytest.raises(ValidationError):
            LayoutEffectiveResponse.model_validate({"level": "role", "fallback": False})
        with pytest.raises(ValidationError):
            LayoutEffectiveResponse.model_validate({"level": "role", "source": "role"})

    async def test_layout_response_serialises_fields(self) -> None:
        """字段清单按插入序序列化（前端按序渲染）。"""
        response = LayoutEffectiveResponse(
            level="tenant",
            source="tenant",
            fallback=False,
            fields=ConcurrentStableList((_field(key="a"), _field(key="b"))),
        )

        payload = response.model_dump(mode="json")

        assert [item["key"] for item in payload["fields"]] == ["a", "b"]


class TestValidateContracts(PlatformUnitCase):
    """动态校验请求与响应。"""

    async def test_request_values_default_empty(self) -> None:
        """待校验值缺省为空映射（允许提交空表单）。"""
        request = FormValidateRequest()

        assert isinstance(request.values, ConcurrentStableDict)
        assert not request.values

    async def test_error_item_defaults(self) -> None:
        """错误项的消息缺省为空（前端按 rule 取词）。"""
        error = ValidateFieldError(field_key="name", rule="required")

        assert error.message is None
        with pytest.raises(ValidationError):
            ValidateFieldError.model_validate({"field_key": "name"})

    async def test_response_errors_default_empty_and_valid_required(self) -> None:
        """校验通过时错误清单为空；`valid` 必填。"""
        response = FormValidateResponse(valid=True)

        assert isinstance(response.errors, ConcurrentStableList)
        assert not response.errors
        with pytest.raises(ValidationError):
            FormValidateResponse.model_validate({})
