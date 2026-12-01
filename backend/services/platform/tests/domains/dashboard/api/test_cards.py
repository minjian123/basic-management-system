"""工作台卡片管理端点（Kiwi 3186）：列示、新建数据集卡、编辑与删除的双轨保护。

读端点挂 `dashboard:query`、写端点挂 `dashboard:manage`（系统管理员身份豁免逐码校验）。
内置卡由平台种子登记，租户**只可停用**：改定义与删除一律 40308；数据集卡可增删改。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.dashboard.repositories.card import DashboardCardRepository
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3186)

_CARDS_PATH = "/api/v1/dashboard/cards"


class TestListCardsEndpoint(PlatformTenantSessionCase):
    """列示端点。"""

    async def test_lists_own_card(self) -> None:
        """列示含本用例自造卡片（包含性断言，不依赖种子卡片数量）。"""
        card = await self.create_dashboard_card(suffix="api", card_type="dataset", dataset_id="ns_ds", chart_type="bar")

        response = await self.http.get(_CARDS_PATH)

        payload = response.json()["data"]
        assert response.status_code == 200
        assert self.slug("api") in {item["code"] for item in payload["items"]}
        assert payload["total"] == len(payload["items"])
        assert int(card.id) > 0

    async def test_filters_by_type(self) -> None:
        """类型筛选只回该类型（且必含本用例数据集卡）。"""
        await self.create_dashboard_card(suffix="ds", card_type="dataset", dataset_id="ns_ds", chart_type="bar")

        response = await self.http.get(_CARDS_PATH, params={"card_type": "dataset"})

        items = response.json()["data"]["items"]
        assert items
        assert {item["card_type"] for item in items} == {"dataset"}


class TestCreateCardEndpoint(PlatformTenantSessionCase):
    """新建端点。"""

    async def test_creates_dataset_card(self) -> None:
        """新建数据集卡成功（回主键、多语言与状态）。"""
        response = await self.http.post(
            _CARDS_PATH,
            json={
                "code": self.slug("new"),
                "name": "新卡",
                "dataset_id": "ns_ds",
                "chart_type": "bar",
                "i18n": {"zh-CN": "新卡"},
            },
        )

        payload = response.json()["data"]
        assert response.status_code == 200
        assert (payload["code"], payload["card_type"], payload["status"]) == (self.slug("new"), "dataset", "enabled")
        assert dict(payload["i18n"]) == {"zh-CN": "新卡"}

    async def test_rejects_builtin_card(self) -> None:
        """内置卡不可由租户新建（40308）。"""
        response = await self.http.post(
            _CARDS_PATH,
            json={
                "code": self.slug("bin"),
                "name": "内置",
                "card_type": "builtin",
                "dataset_id": "ns_ds",
                "chart_type": "bar",
            },
        )

        assert response.json()["code"] == 40308

    async def test_rejects_duplicate_code(self) -> None:
        """标识重复（40302）。"""
        await self.create_dashboard_card(suffix="dup", card_type="dataset", dataset_id="ns_ds", chart_type="bar")

        response = await self.http.post(
            _CARDS_PATH,
            json={"code": self.slug("dup"), "name": "重复", "dataset_id": "ns_ds", "chart_type": "bar"},
        )

        assert response.json()["code"] == 40302


class TestUpdateAndDeleteCardEndpoint(PlatformTenantSessionCase):
    """编辑与删除端点。"""

    async def test_update_builtin_rejects_definition(self) -> None:
        """内置卡改定义 40308、只改状态放行。"""
        await self.create_dashboard_card(suffix="bin2", card_type="builtin")

        rejected = await self.http.put(f"{_CARDS_PATH}/{self.slug('bin2')}", json={"name": "改名"})
        accepted = await self.http.put(f"{_CARDS_PATH}/{self.slug('bin2')}", json={"status": "disabled"})

        assert rejected.json()["code"] == 40308
        assert accepted.json()["data"]["status"] == "disabled"

    async def test_update_missing_card(self) -> None:
        """卡片不存在（40301）。"""
        response = await self.http.put(f"{_CARDS_PATH}/{self.slug('absent')}", json={"name": "名"})

        assert response.json()["code"] == 40301

    async def test_delete_dataset_card(self) -> None:
        """数据集卡删除成功（软删后按标识查不到）。"""
        await self.create_dashboard_card(suffix="del", card_type="dataset", dataset_id="ns_ds", chart_type="bar")

        response = await self.http.delete(f"{_CARDS_PATH}/{self.slug('del')}")

        assert response.json()["data"]["applied"] is True
        assert await DashboardCardRepository(self.session).get_by_code(self.slug("del")) is None

    async def test_delete_builtin_rejected(self) -> None:
        """内置卡不可删除（40308）、不存在（40301）。"""
        await self.create_dashboard_card(suffix="bin3", card_type="builtin")

        rejected = await self.http.delete(f"{_CARDS_PATH}/{self.slug('bin3')}")
        missing = await self.http.delete(f"{_CARDS_PATH}/{self.slug('absent')}")

        assert rejected.json()["code"] == 40308
        assert missing.json()["code"] == 40301
