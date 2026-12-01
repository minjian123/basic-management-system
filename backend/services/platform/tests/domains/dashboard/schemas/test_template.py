"""工作台模板契约（Kiwi 3196）：模板行口径、新建 / 编辑请求与删除结果。

契约用例只校验模型口径（不涉库）：模板按层级（平台 / 角色）区分，编辑不得改 `scope` 与 `role_id`
（故这两项不在编辑请求里），卡片数由布局反算。
"""

from __future__ import annotations

# pyright: reportCallIssue=false
# 理由：负向契约用例故意少传必填字段（验证「缺参即拒收」），静态检查会把这类调用判为缺参数。
import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.dashboard.schemas.template import (
    DashboardTemplateCreate,
    DashboardTemplateDeleteResult,
    DashboardTemplateList,
    DashboardTemplateRow,
    DashboardTemplateUpdate,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3196)


class TestTemplateRow(PlatformUnitCase):
    """模板行。"""

    async def test_stringifies_ids(self) -> None:
        """模板主键与角色主键一律字符串化。"""
        row = DashboardTemplateRow(
            id=1234567890123456789,
            scope="role",
            role_id=987654321098765432,
            name="角色模板",
            status="enabled",
            card_count=3,
        )

        assert str(row.id) == "1234567890123456789"
        assert str(row.role_id) == "987654321098765432"
        assert row.card_count == 3

    async def test_card_count_non_negative(self) -> None:
        """卡片数非负（空布局为 0）。"""
        with pytest.raises(ValidationError):
            DashboardTemplateRow.model_validate(
                {"id": 1, "scope": "platform", "role_id": 0, "name": "平台", "status": "enabled", "card_count": -1}
            )


class TestTemplateWriteContracts(PlatformUnitCase):
    """新建 / 编辑请求。"""

    async def test_create_defaults(self) -> None:
        """角色主键缺省 0（平台层级）、状态缺省启用、布局配置缺省空。"""
        request = DashboardTemplateCreate(scope="platform", name="平台默认布局")

        assert (request.role_id, request.status) == (0, "enabled")
        assert isinstance(request.layout_config, ConcurrentStableDict)
        assert not request.layout_config

    async def test_create_requires_scope_and_name(self) -> None:
        """层级与名称必填。"""
        with pytest.raises(ValidationError):
            DashboardTemplateCreate(name="模板")
        with pytest.raises(ValidationError):
            DashboardTemplateCreate(scope="role")

    async def test_update_cannot_change_scope_or_role(self) -> None:
        """编辑请求不得携带 `scope` / `role_id`（契约禁额外字段，携带即拒收）。"""
        request = DashboardTemplateUpdate.model_validate({"name": "新名"})

        assert request.name == "新名"
        assert not hasattr(request, "scope")
        assert not hasattr(request, "role_id")
        with pytest.raises(ValidationError):
            DashboardTemplateUpdate.model_validate({"scope": "platform"})
        with pytest.raises(ValidationError):
            DashboardTemplateUpdate.model_validate({"role_id": 5})

    async def test_update_all_optional(self) -> None:
        """编辑三项全可缺省。"""
        request = DashboardTemplateUpdate()

        assert (request.name, request.layout_config, request.status) == (None, None, None)


class TestTemplateListAndDelete(PlatformUnitCase):
    """清单与删除结果。"""

    async def test_list_defaults_empty_and_total_required(self) -> None:
        """清单缺省空、总数必填。"""
        listing = DashboardTemplateList(total=0)

        assert isinstance(listing.items, ConcurrentStableList)
        assert not listing.items
        with pytest.raises(ValidationError):
            DashboardTemplateList.model_validate({})

    async def test_delete_result(self) -> None:
        """删除结果只带是否删到。"""
        assert DashboardTemplateDeleteResult(applied=False).applied is False
