"""工作台角标响应契约（Kiwi 3193）：计数非负、原因长度上限与聚合两角标必填。

契约用例只校验模型口径（不涉库）：不可用角标由前端按 `available` 隐藏，故计数恒非负、原因可空。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.dashboard.schemas.badge import DashboardBadgeCount, DashboardBadges
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3193)


class TestDashboardBadgeCount(PlatformUnitCase):
    """单个角标。"""

    async def test_defaults(self) -> None:
        """原因缺省为空（可用角标不带原因）。"""
        badge = DashboardBadgeCount(count=3, available=True)

        assert badge.reason is None

    async def test_rejects_negative_count(self) -> None:
        """计数为负拒收（不可用时前端只认 0）。"""
        with pytest.raises(ValidationError):
            DashboardBadgeCount(count=-1, available=False)

    async def test_requires_availability(self) -> None:
        """可用性必填（前端据此显隐）。"""
        with pytest.raises(ValidationError):
            DashboardBadgeCount.model_validate({"count": 0})

    async def test_reason_length_bounded(self) -> None:
        """原因最长 64 字符。"""
        assert DashboardBadgeCount(count=0, available=False, reason="r" * 64).reason == "r" * 64
        with pytest.raises(ValidationError):
            DashboardBadgeCount(count=0, available=False, reason="r" * 65)


class TestDashboardBadges(PlatformUnitCase):
    """角标聚合响应。"""

    async def test_requires_both_badges(self) -> None:
        """待办与未读两个角标都必填（统一出口不能只回一个）。"""
        badges = DashboardBadges(
            todo=DashboardBadgeCount(count=0, available=False, reason="workflow_unavailable"),
            notification=DashboardBadgeCount(count=2, available=True),
        )

        payload = badges.model_dump(mode="json")

        assert payload["todo"]["available"] is False
        assert payload["notification"]["count"] == 2
        with pytest.raises(ValidationError):
            DashboardBadges.model_validate({"todo": {"count": 0, "available": True}})
