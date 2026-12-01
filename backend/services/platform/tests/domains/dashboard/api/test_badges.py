"""工作台角标端点（Kiwi 3185）：登录即可的顶栏 / 侧边栏角标统一出口。

待办由领域端口给（工作流未落地前占位不可用），未读由通知服务内部端点给（唯一口径在通知中心）。
任一来源不可用只把该角标标为不可用，接口恒 200、不阻断整页。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3185)

_BADGES_PATH = "/api/v1/dashboard/badges"


class TestBadgesEndpoint(PlatformSessionCase):
    """角标端点。"""

    async def test_returns_both_badges(self) -> None:
        """恒回待办与未读两个角标（结构稳定，前端按 available 显隐）。"""
        response = await self.http.get(_BADGES_PATH)

        payload = response.json()["data"]
        assert response.status_code == 200
        assert set(payload) == {"todo", "notification"}
        assert isinstance(payload["todo"]["count"], int)
        assert isinstance(payload["notification"]["count"], int)

    async def test_todo_placeholder_unavailable(self) -> None:
        """待办占位恒不可用（工作流未落地），原因为 `workflow_unavailable`。"""
        response = await self.http.get(_BADGES_PATH)

        todo = response.json()["data"]["todo"]
        assert todo["available"] is False
        assert todo["reason"] == "workflow_unavailable"

    async def test_notification_is_available_or_degraded(self) -> None:
        """未读角标要么可用（有对端）、要么带降级原因（不可达 / 非 2xx / 载荷非法）。"""
        response = await self.http.get(_BADGES_PATH)

        notification = response.json()["data"]["notification"]
        if notification["available"]:
            assert isinstance(notification["count"], int)
            assert notification["reason"] is None
        else:
            assert notification["reason"] == "notification_unavailable"
            assert not notification["count"]
