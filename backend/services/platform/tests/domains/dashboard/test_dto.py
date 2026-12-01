"""首页工作台域只读 DTO（Kiwi 3182）：角标计数视图的默认值、冻结语义与可用性口径。

`dto.py` 只有 `BadgeCountView` 一个值对象：来源不可用时前端隐藏角标而非报错，故「计数归零 +
可用性为假 + 带原因」三件事必须稳定。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from bms_platform.domains.dashboard import dto
from bms_platform.domains.dashboard.dto import BadgeCountView
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3182)


class TestBadgeCountView(PlatformUnitCase):
    """角标计数视图。"""

    async def test_defaults_are_available_and_zero(self) -> None:
        """缺省可用、计数 0、无原因（前端按可用性决定显隐）。"""
        view = BadgeCountView()

        assert (view.count, view.available, view.reason) == (0, True, None)

    async def test_unavailable_carries_reason(self) -> None:
        """不可用时计数归零并带原因（工作流 / 通知两类来源）。"""
        workflow = BadgeCountView(available=False, reason="workflow_unavailable")
        notification = BadgeCountView(available=False, reason="notification_unavailable")

        assert (workflow.count, workflow.available) == (0, False)
        assert workflow.reason == "workflow_unavailable"
        assert notification.reason == "notification_unavailable"

    async def test_frozen(self) -> None:
        """实例不可变。"""
        view = BadgeCountView(count=3)

        with pytest.raises(FrozenInstanceError):
            view.count = 4  # type: ignore[misc]

    async def test_declares_single_dto(self) -> None:
        """`dto.__all__` 恰好一项。"""
        assert list(dto.__all__) == ["BadgeCountView"]
