"""图标注册表占位实现（Kiwi 2958）。

为什么钉住：未接入通用能力阶段时图标注册表走占位，占位行为即线上行为：
① 清单恒空（不臆造图标），取图标恒未命中并抛 `NotFoundError`（404）；
② 新增 / 更新固定回显入参，标识由图标键派生、图标键派生值走统一助手——前端据此可预览；
③ 更新未提供的字段回落占位值（名称回落图标键、分组与 SVG 回落空串、状态回落启用）；
④ 删除恒 True（占位不做引用检查）。
"""

# pyright: reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import NotFoundError
from bms_core.icon.base import IconDraft, IconPatch
from bms_core.icon.null import NullIconRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2958)


class TestNullIconRegistry(UnitCase):
    """占位图标注册表。"""

    async def test_list_is_empty_regardless_of_filters(self) -> None:
        """清单恒空，过滤参数被忽略。"""
        registry = NullIconRegistry()

        icons = await registry.list(category="biz", status="active", keyword="采购")

        assert not icons

    async def test_get_misses_with_not_found(self) -> None:
        """取图标恒未命中：404 且提示带图标键。"""
        with pytest.raises(NotFoundError) as exc:
            await NullIconRegistry().get("purchase_order")

        assert exc.value.http_status == 404
        assert "purchase_order" in str(exc.value)

    async def test_create_echoes_draft_with_placeholder_id_and_key(self) -> None:
        """新增回显入参：标识前缀派生、图标键经统一助手生成、状态缺省启用。"""
        draft = IconDraft(
            code="purchase_order",
            name="采购单",
            category="biz",
            tags=ConcurrentStableList(("采购",)),
            svg="<svg/>",
        )

        info = await NullIconRegistry().create(draft)

        assert info.id == "null-purchase_order"
        assert info.code == "purchase_order"
        assert info.name == "采购单"
        assert info.category == "biz"
        assert list(info.tags) == ["采购"]
        assert info.status == "active"
        assert info.icon_key == "custom:purchase_order"

    async def test_update_falls_back_when_fields_omitted(self) -> None:
        """更新只给名称时，其余字段回落占位值（图标键、空分组 / SVG、缺省状态）。"""
        info = await NullIconRegistry().update("purchase_order", IconPatch(name="采购单据"))

        assert info.name == "采购单据"
        assert info.category == ""
        assert info.svg == ""
        assert not info.tags
        assert info.status == "active"
        assert info.icon_key == "custom:purchase_order"

    async def test_update_uses_provided_fields(self) -> None:
        """更新提供全部字段时原样回显（含状态与标签）。"""
        patch = IconPatch(
            name="采购单",
            category="biz",
            tags=ConcurrentStableList(("采购", "单据")),
            svg="<svg/>",
            status="disabled",
        )

        info = await NullIconRegistry().update("purchase_order", patch)

        assert info.name == "采购单"
        assert info.category == "biz"
        assert list(info.tags) == ["采购", "单据"]
        assert info.svg == "<svg/>"
        assert info.status == "disabled"

    async def test_delete_always_reports_true(self) -> None:
        """删除恒 True（占位不校验存在性与引用）。"""
        assert await NullIconRegistry().delete("any_code") is True

    def test_null_registry_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullIconRegistry().plugin_name == "null"
