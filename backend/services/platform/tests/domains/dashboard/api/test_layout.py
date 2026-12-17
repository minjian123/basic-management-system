"""工作台个人布局端点（Kiwi 3188）：解析 / 保存 / 一键重置（登录即可，无权限码）。

个人布局是登录用户对自身数据的操作：读取容错（剔除失效卡片并告警）、保存严格（拒越界 / 重叠 /
非法引用），服务端一次性做三级回退，前端不做级联。

**每个用例用独立主体**：个人布局偏好按 `(user_id, 'dashboard.layout')` 存一行，用默认测试主体会让
同文件用例（并行分发）互相覆盖，故以命名空间派生主体签发认证头。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from tests_support.auth import auth_headers
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3188)

_LAYOUT_PATH = "/api/v1/dashboard/layout"


class TestLayoutEndpoint(PlatformTenantSessionCase):
    """个人布局三个动作。"""

    def _headers(self) -> ConcurrentStableDict[str, str]:
        """本用例专属主体的认证头（避免与默认主体共用个人布局行）。

        Returns:
            ConcurrentStableDict[str, str]: 认证头。
        """
        return ConcurrentStableDict(auth_headers(subject=str(self.user_id())))

    async def test_returns_structure_and_catalog(self) -> None:
        """回解析结构 + 可选卡片清单（来源 / 回退标记 / 告警齐全）。"""
        await self.create_dashboard_card(suffix="lay", sort=1)
        # 直接落库造数绕过管理端点，需按生产失效口径（改卡片触发版本递增）让目录缓存重算。
        bumped = await self.http.put(f"/api/v1/dashboard/cards/{self.slug('lay')}", json={"status": "enabled"})
        assert bumped.status_code == 200

        response = await self.http.get(_LAYOUT_PATH, headers=self._headers())

        payload = response.json()["data"]
        assert response.status_code == 200
        assert payload["source"] in {"personal", "role", "platform", "empty"}
        assert isinstance(payload["fallback"], bool)
        assert self.slug("lay") in {item["code"] for item in payload["available_cards"]}

    async def test_personal_layout_hit_after_save(self) -> None:
        """保存后再次解析来源为个人布局（本人缓存已失效）。"""
        await self.create_dashboard_card(suffix="mine")
        headers = self._headers()
        await self.http.put(
            _LAYOUT_PATH,
            headers=headers,
            json={"layout": {"cards": [{"code": self.slug("mine"), "x": 0, "y": 0, "w": 4, "h": 2}]}},
        )

        response = await self.http.get(_LAYOUT_PATH, headers=headers)

        assert response.json()["data"]["source"] == "personal"

    async def test_rejects_invalid_structure(self) -> None:
        """结构非法（越界）时 40304，并回问题清单。"""
        response = await self.http.put(
            _LAYOUT_PATH,
            headers=self._headers(),
            json={"layout": {"cards": [{"code": self.slug("x"), "x": 99, "y": 0, "w": 4, "h": 2}]}},
        )

        assert response.json()["code"] == 40304

    async def test_rejects_unknown_card(self) -> None:
        """引用未注册卡片时 40301。"""
        response = await self.http.put(
            _LAYOUT_PATH,
            headers=self._headers(),
            json={"layout": {"cards": [{"code": self.slug("ghost"), "x": 0, "y": 0, "w": 4, "h": 2}]}},
        )

        assert response.json()["code"] == 40301

    async def test_saves_and_warns_disabled(self) -> None:
        """引用已停用卡片：写入成功并回 `card_disabled` 告警。"""
        await self.create_dashboard_card(suffix="off", status="disabled")

        response = await self.http.put(
            _LAYOUT_PATH,
            headers=self._headers(),
            json={"layout": {"cards": [{"code": self.slug("off"), "x": 0, "y": 0, "w": 4, "h": 2}]}},
        )

        payload = response.json()["data"]
        assert payload["applied"] is True
        assert [item["reason"] for item in payload["warnings"]] == ["card_disabled"]

    async def test_reset_reports_removal(self) -> None:
        """有个人布局时重置回真、无个人布局时回假。"""
        await self.create_dashboard_card(suffix="reset")
        headers = self._headers()
        await self.http.put(
            _LAYOUT_PATH,
            headers=headers,
            json={"layout": {"cards": [{"code": self.slug("reset"), "x": 0, "y": 0, "w": 4, "h": 2}]}},
        )

        first = await self.http.delete(_LAYOUT_PATH, headers=headers)
        second = await self.http.delete(_LAYOUT_PATH, headers=headers)

        assert first.json()["data"]["applied"] is True
        assert second.json()["data"]["applied"] is False
