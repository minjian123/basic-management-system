"""表单定制域只读 DTO（Kiwi 3164）：四类值对象的默认值、冻结语义与字段口径。

`dto.py` 只承载跨域出口的不可变数据类（无 `from_model`、无查询）；本用例直接构造，
验证「字段缺省值稳定」「集合字段是冻结形态」「实例不可变」三项承诺。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_platform.domains.form_design import dto
from bms_platform.domains.form_design.dto import (
    EffectiveLayoutView,
    ExtFieldSummary,
    FieldSpec,
    ImportColumn,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3164)


class TestFieldSpec(PlatformUnitCase):
    """合并字段清单项。"""

    async def test_defaults(self) -> None:
        """来源分组缺省平台、排序 0、状态 active、可拖入、属性空、权限全开。"""
        spec = FieldSpec(key="name", label="名称", type="input")

        assert (spec.group, spec.sort, spec.status, spec.disabled) == ("platform", 0, "active", False)
        assert not spec.attrs
        assert spec.permission is None

    async def test_attrs_are_frozen_collection(self) -> None:
        """属性字段的缺省工厂产出冻结形态（值对象不共享可变容器）。"""
        spec = FieldSpec(key="name", label="名称", type="input")

        assert isinstance(spec.attrs, ConcurrentStableFrozenDict)

    async def test_frozen(self) -> None:
        """实例不可变。"""
        spec = FieldSpec(key="name", label="名称", type="input")

        with pytest.raises(FrozenInstanceError):
            spec.label = "改不了"  # type: ignore[misc]


class TestEffectiveLayoutView(PlatformUnitCase):
    """生效布局视图。"""

    async def test_defaults_for_optional_collections(self) -> None:
        """选项集与权限标记缺省为空集合（不是 None），字段清单缺省为空。"""
        view = EffectiveLayoutView(
            layout=ConcurrentStableFrozenDict({}),
            fields=ConcurrentStableFrozenList(),
            level="role",
            source="empty",
            fallback=True,
        )

        assert not view.option_sets
        assert not view.permissions
        assert isinstance(view.option_sets, ConcurrentStableFrozenList)
        assert isinstance(view.permissions, ConcurrentStableFrozenDict)

    async def test_carries_source_and_fallback(self) -> None:
        """来源层级与空回退标记原样保留（渲染路径据此决定提示）。"""
        view = EffectiveLayoutView(
            layout=ConcurrentStableFrozenDict({"main": ConcurrentStableDict[str, object]()}),
            fields=ConcurrentStableFrozenList(),
            level="tenant",
            source="tenant",
            fallback=False,
        )

        assert (view.level, view.source, view.fallback) == ("tenant", "tenant", False)


class TestExtFieldSummary(PlatformUnitCase):
    """自建字段摘要。"""

    async def test_fields_and_optional_option_set(self) -> None:
        """六个必备字段原样、选项集标识可空。"""
        summary = ExtFieldSummary(
            field_key="ext_a",
            name="自建字段",
            type="text",
            column_name="ext_ext_a",
            ddl_status="active",
            status="enabled",
        )

        assert summary.option_set_key is None
        assert (summary.field_key, summary.column_name, summary.ddl_status) == ("ext_a", "ext_ext_a", "active")

    async def test_frozen(self) -> None:
        """实例不可变。"""
        summary = ExtFieldSummary(
            field_key="ext_a",
            name="自建字段",
            type="text",
            column_name="ext_ext_a",
            ddl_status="pending",
            status="enabled",
        )

        with pytest.raises(FrozenInstanceError):
            summary.status = "disabled"  # type: ignore[misc]


class TestImportColumn(PlatformUnitCase):
    """导入列。"""

    async def test_defaults(self) -> None:
        """只读列缺省非必填、不限长、文本类型、可选值空。"""
        column = ImportColumn(key="name", title="名称")

        assert (column.required, column.max_length, column.value_type) == (False, None, "text")
        assert not column.choices
        assert isinstance(column.choices, ConcurrentStableFrozenList)

    async def test_enum_choices_carried(self) -> None:
        """枚举可选值原样带出（顺序即前端下拉顺序）。"""
        column = ImportColumn(key="status", title="状态", choices=ConcurrentStableFrozenList(("enabled", "disabled")))

        assert list(column.choices) == ["enabled", "disabled"]


class TestDtoSurface(PlatformUnitCase):
    """导出面。"""

    async def test_declares_four_dtos(self) -> None:
        """`dto.__all__` 恰好四类值对象。"""
        assert sorted(dto.__all__) == sorted(("EffectiveLayoutView", "ExtFieldSummary", "FieldSpec", "ImportColumn"))
