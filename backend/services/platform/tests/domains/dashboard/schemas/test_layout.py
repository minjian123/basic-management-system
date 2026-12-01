"""工作台布局契约（Kiwi 3195）：放置项坐标边界、解析结构来源与保存 / 重置结果。

契约用例只校验模型口径（不涉库）：网格坐标必须落在 12 列内，解析结构是缓存形态（不含可选卡片
清单与文案），保存结果带「已停用卡片」告警。
"""

from __future__ import annotations

# pyright: reportCallIssue=false
# 理由：负向契约用例故意少传必填字段（验证「缺参即拒收」），静态检查会把这类调用判为缺参数。
import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.dashboard.schemas.layout import (
    DashboardLayoutCard,
    DashboardLayoutIssue,
    DashboardLayoutPayload,
    DashboardLayoutResetResult,
    DashboardLayoutResolve,
    DashboardLayoutSaveRequest,
    DashboardLayoutSaveResult,
    DashboardLayoutStructure,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3195)


class TestLayoutCard(PlatformUnitCase):
    """布局放置项。"""

    async def test_defaults_visible(self) -> None:
        """缺省可见（不可见不占网格）。"""
        card = DashboardLayoutCard(code="ns_card", x=0, y=0, w=4, h=2)

        assert card.visible is True

    async def test_coordinate_bounds(self) -> None:
        """列偏移 0~11、宽 2~12、高 2~6（越界拒收）。"""
        assert DashboardLayoutCard(code="ab", x=11, y=0, w=2, h=2).x == 11
        with pytest.raises(ValidationError):
            DashboardLayoutCard(code="ab", x=12, y=0, w=2, h=2)
        with pytest.raises(ValidationError):
            DashboardLayoutCard(code="ab", x=0, y=0, w=13, h=2)
        with pytest.raises(ValidationError):
            DashboardLayoutCard(code="ab", x=0, y=-1, w=2, h=2)

    async def test_code_length_bounds(self) -> None:
        """卡片标识 2~64。"""
        with pytest.raises(ValidationError):
            DashboardLayoutCard(code="a", x=0, y=0, w=2, h=2)


class TestLayoutPayloadAndStructure(PlatformUnitCase):
    """载荷与解析结构。"""

    async def test_payload_defaults_empty(self) -> None:
        """卡片清单缺省为空（空布局）。"""
        payload = DashboardLayoutPayload()

        assert isinstance(payload.cards, ConcurrentStableList)
        assert not payload.cards

    async def test_payload_keeps_insertion_order(self) -> None:
        """放置清单按插入序序列化（排布顺序即前端渲染顺序）。"""
        payload = DashboardLayoutPayload(
            cards=ConcurrentStableList(
                (
                    DashboardLayoutCard(code="ns_a", x=0, y=0, w=4, h=2),
                    DashboardLayoutCard(code="ns_b", x=4, y=0, w=4, h=2),
                )
            )
        )

        assert [item["code"] for item in payload.model_dump(mode="json")["cards"]] == ["ns_a", "ns_b"]

    async def test_structure_requires_source(self) -> None:
        """来源层级必填、角色与模板主键字符串化。"""
        structure = DashboardLayoutStructure(
            layout=DashboardLayoutPayload(),
            source="personal",
            role_id=1234567890123456789,
            template_id=0,
            fallback=False,
        )

        assert str(structure.role_id) == "1234567890123456789"
        with pytest.raises(ValidationError):
            DashboardLayoutStructure.model_validate(
                {"layout": {"cards": []}, "role_id": 0, "template_id": 0, "fallback": False}
            )

    async def test_issue_requires_reason(self) -> None:
        """问题项原因必填、卡片标识缺省空串（结构级问题）。"""
        issue = DashboardLayoutIssue(reason="overlap")

        assert issue.code == ""
        with pytest.raises(ValidationError):
            DashboardLayoutIssue(code="ns_card")

    async def test_resolve_adds_available_cards(self) -> None:
        """解析响应在结构之上补可选卡片清单（缓存形态不含它）。"""
        resolve = DashboardLayoutResolve(
            layout=DashboardLayoutPayload(),
            source="empty",
            role_id=0,
            template_id=0,
            fallback=True,
        )

        assert isinstance(resolve.available_cards, ConcurrentStableList)
        assert not resolve.available_cards


class TestLayoutResults(PlatformUnitCase):
    """保存 / 重置结果。"""

    async def test_save_request_defaults(self) -> None:
        """布局配置缺省空映射。"""
        request = DashboardLayoutSaveRequest()

        assert isinstance(request.layout, ConcurrentStableDict)
        assert not request.layout

    async def test_save_result_defaults(self) -> None:
        """保存结果告警缺省空、`applied` 必填。"""
        result = DashboardLayoutSaveResult(applied=True)

        assert isinstance(result.warnings, ConcurrentStableList)
        assert not result.warnings
        with pytest.raises(ValidationError):
            DashboardLayoutSaveResult.model_validate({})

    async def test_reset_result(self) -> None:
        """重置结果只带是否删到既有个人布局。"""
        assert DashboardLayoutResetResult(applied=False).applied is False
