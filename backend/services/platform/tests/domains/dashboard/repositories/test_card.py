"""工作台卡片仓储（Kiwi 3191）：排序与筛选、按标识取活行、卡片名多语言读写。

卡片注册表与卡片名多语言附表都在租户库（附表归属列 `mid`）。多语言读写委托基座统一助手，
本用例验证「按语言优先级取首个非空」「全量分组」「整份覆盖」与「连带软删」四条外部行为。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_platform.domains.dashboard.repositories.card import (
    DashboardCardI18nRepository,
    DashboardCardRepository,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3191)


class TestCardRepository(PlatformTenantDbCase):
    """卡片注册表。"""

    async def test_list_orders_by_sort_then_code(self) -> None:
        """按 `sort` 升序、同序按标识升序。"""
        await self.create_dashboard_card(suffix="c", sort=20)
        await self.create_dashboard_card(suffix="a", sort=10)
        await self.create_dashboard_card(suffix="b", sort=10)

        rows = await DashboardCardRepository(self.session).list_cards()

        mine = [row.code for row in rows if row.code.startswith(self.ns.prefix)]
        assert mine == [self.slug("a"), self.slug("b"), self.slug("c")]

    async def test_list_filters_type_and_status(self) -> None:
        """类型筛选与仅启用筛选各自生效。"""
        await self.create_dashboard_card(suffix="on", card_type="builtin")
        await self.create_dashboard_card(
            suffix="off", card_type="dataset", status="disabled", dataset_id="ns_ds", chart_type="bar"
        )
        repository = DashboardCardRepository(self.session)

        datasets = await repository.list_cards(card_type="dataset")
        enabled = await repository.list_cards(enabled_only=True)

        assert {row.code for row in datasets} >= {self.slug("off")}
        assert self.slug("off") not in {row.code for row in enabled}
        assert self.slug("on") in {row.code for row in enabled}

    async def test_get_by_code_includes_disabled(self) -> None:
        """按标识取活行含停用（停用卡仍可被管理面编辑）；不存在回 None。"""
        await self.create_dashboard_card(suffix="off", status="disabled")
        repository = DashboardCardRepository(self.session)

        row = await repository.get_by_code(self.slug("off"))

        assert row is not None
        assert row.status == "disabled"
        assert await repository.get_by_code(self.slug("absent")) is None

    async def test_soft_deleted_card_excluded(self) -> None:
        """软删卡片不再被读取（可重建同标识）。"""
        card = await self.create_dashboard_card(suffix="gone")
        card.soft_delete()
        await self.session.commit()
        repository = DashboardCardRepository(self.session)

        assert await repository.get_by_code(self.slug("gone")) is None
        assert self.slug("gone") not in {row.code for row in await repository.list_cards()}


class TestCardI18nRepository(PlatformTenantDbCase):
    """卡片名多语言附表。"""

    async def test_load_names_by_priority(self) -> None:
        """按语言优先级取首个非空。"""
        card = await self.create_dashboard_card(suffix="i18n")
        await self.create_dashboard_card_i18n(
            card_id=int(card.id), names=ConcurrentStableFrozenDict({"zh-CN": "中文名", "en-US": "English"})
        )
        repository = DashboardCardI18nRepository(self.session)

        names = await repository.load_names(
            ConcurrentStableList((int(card.id),)), locales=ConcurrentStableList(("en-US", "zh-CN"))
        )

        assert dict(names) == {int(card.id): "English"}

    async def test_load_all_names_groups_by_card(self) -> None:
        """全量文案按卡片分组、按语言排序。"""
        card = await self.create_dashboard_card(suffix="all")
        await self.create_dashboard_card_i18n(
            card_id=int(card.id), names=ConcurrentStableFrozenDict({"zh-CN": "中文", "en-US": "English"})
        )
        repository = DashboardCardI18nRepository(self.session)

        grouped = await repository.load_all_names(
            ConcurrentStableList((int(card.id),)), locales=ConcurrentStableList(("zh-CN",))
        )

        assert dict(grouped[int(card.id)]) == {"zh-CN": "中文", "en-US": "English"}

    async def test_load_all_names_empty_input(self) -> None:
        """空卡片清单直接回空（不查库）。"""
        assert not await DashboardCardI18nRepository(self.session).load_all_names(
            ConcurrentStableList(), locales=ConcurrentStableList(("zh-CN",))
        )

    async def test_replace_names_overwrites(self) -> None:
        """整份覆盖：旧语言行被清、只留本次写入。"""
        card = await self.create_dashboard_card(suffix="rep")
        card_id = int(card.id)
        await self.create_dashboard_card_i18n(
            card_id=card_id, names=ConcurrentStableFrozenDict({"zh-CN": "旧", "en-US": "Old"})
        )
        repository = DashboardCardI18nRepository(self.session)

        await repository.replace_names(card_id, ConcurrentStableDict({"zh-CN": "新"}))

        grouped = await repository.load_all_names(
            ConcurrentStableList((card_id,)), locales=ConcurrentStableList(("zh-CN",))
        )
        assert dict(grouped[card_id]) == {"zh-CN": "新"}

    async def test_soft_delete_names_clears(self) -> None:
        """连带软删后不再装载（卡片删除时一并清理）。"""
        card = await self.create_dashboard_card(suffix="del")
        card_id = int(card.id)
        await self.create_dashboard_card_i18n(card_id=card_id, names=ConcurrentStableFrozenDict({"zh-CN": "待删"}))
        repository = DashboardCardI18nRepository(self.session)

        await repository.soft_delete_names(card_id)

        assert not await repository.load_names(
            ConcurrentStableList((card_id,)), locales=ConcurrentStableList(("zh-CN",))
        )
        assert not await repository.load_all_names(
            ConcurrentStableList((card_id,)), locales=ConcurrentStableList(("zh-CN",))
        )
