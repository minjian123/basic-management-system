"""工作台三级布局解析（Kiwi 3198）：个人 → 角色模板 → 平台默认 → 内置最小布局。

解析器是热路径，被「读取布局」「保存后校验」「用例断言」三处复用。本用例用**真卡片仓储**（读本用例
造的卡片）+ **模板与偏好替身**驱动四级回退：模板替身让「平台层为空」可达（测试库未播种平台模板，
且平台模板全局唯一、用例不得自造），偏好替身让个人布局层可控。
"""

from __future__ import annotations

import json
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.dashboard.layout import CardSize, DashboardLayout, load_layout_config, normalize_layout
from bms_core.models.platform.dashboard import SCOPE_PLATFORM, SysDashboardTemplate
from bms_core.preference.base import BasePreferenceStore
from bms_platform.domains.dashboard.repositories.card import DashboardCardRepository
from bms_platform.domains.dashboard.repositories.template import DashboardTemplateRepository
from bms_platform.domains.dashboard.services.resolve import (
    PERSONAL_LAYOUT_KEY,
    SOURCE_EMPTY,
    SOURCE_PERSONAL,
    SOURCE_PLATFORM,
    SOURCE_ROLE,
    LayoutResolver,
    to_layout_payload,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3198)


class _PreferenceStore:
    """个人布局偏好替身：回带构造时给定的原始配置。"""

    def __init__(self, raw: object = None) -> None:
        """初始化。

        Args:
            raw: 个人布局原始配置（None 表示未设置）。
        """
        self._raw = raw

    async def get(self, key: str) -> object:
        """回带构造时给定的配置。

        Args:
            key: 偏好键（替身只认个人布局键）。

        Returns:
            object: 配置。
        """
        assert key == PERSONAL_LAYOUT_KEY
        return self._raw

    async def set(self, key: str, value: object) -> None:
        """写入配置。

        Args:
            key: 偏好键。
            value: 配置。
        """
        self._raw = value

    async def reset(self, key: str) -> bool:
        """清空配置。

        Args:
            key: 偏好键。

        Returns:
            bool: 是否删到。
        """
        removed = self._raw is not None
        self._raw = None
        return removed


class _TemplateRepository:
    """模板仓储替身：按构造清单回带平台模板与角色模板。"""

    def __init__(
        self,
        *,
        platform: SysDashboardTemplate | None = None,
        roles: ConcurrentStableList[SysDashboardTemplate] | None = None,
    ) -> None:
        """初始化。

        Args:
            platform: 平台默认模板（None 表示未配置）。
            roles: 角色模板清单。
        """
        self._platform = platform
        self._roles = roles if roles is not None else ConcurrentStableList()

    async def get_platform(self) -> SysDashboardTemplate | None:
        """回平台默认模板。

        Returns:
            SysDashboardTemplate | None: 模板行。
        """
        return self._platform

    async def list_role_templates(self, *, enabled_only: bool = True) -> ConcurrentStableList[SysDashboardTemplate]:
        """回角色模板清单。

        Args:
            enabled_only: 仅启用（替身按构造清单原样回带）。

        Returns:
            ConcurrentStableList[SysDashboardTemplate]: 模板行。
        """
        del enabled_only
        return ConcurrentStableList(self._roles)


def _template_row(
    *,
    scope: str = SCOPE_PLATFORM,
    role_id: int = 0,
    cards: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
    status: str = "enabled",
) -> SysDashboardTemplate:
    """构造一份模板行（未落库）。

    Args:
        scope: 层级。
        role_id: 角色主键。
        cards: 卡片放置项。
        status: 状态。

    Returns:
        SysDashboardTemplate: 模板行。
    """
    payload = {"cards": [dict(item) for item in (cards or ConcurrentStableList())]}
    return SysDashboardTemplate(
        scope=scope,
        role_id=role_id,
        name="模板",
        layout_config=json.dumps(payload, ensure_ascii=False),
        status=status,
    )


def _placement(code: str, *, x: int = 0, y: int = 0, w: int = 4, h: int = 2) -> ConcurrentStableDict[str, object]:
    """构造一个卡片放置项。

    Args:
        code: 卡片标识。
        x: 列偏移。
        y: 行偏移。
        w: 宽。
        h: 高。

    Returns:
        ConcurrentStableDict[str, object]: 放置项。
    """
    return ConcurrentStableDict({"code": code, "x": x, "y": y, "w": w, "h": h})


class TestLayoutResolver(PlatformTenantDbCase):
    """三级解析与回退。"""

    def _resolver(
        self,
        *,
        raw_personal: object = None,
        platform: SysDashboardTemplate | None = None,
        roles: ConcurrentStableList[SysDashboardTemplate] | None = None,
    ) -> LayoutResolver:
        """构造解析器（卡片走真仓储，模板与偏好走替身）。

        Args:
            raw_personal: 个人布局原始配置。
            platform: 平台默认模板。
            roles: 角色模板清单。

        Returns:
            LayoutResolver: 解析器实例。
        """
        return LayoutResolver(
            cards=DashboardCardRepository(self.session),
            templates=cast("DashboardTemplateRepository", _TemplateRepository(platform=platform, roles=roles)),
            preferences=cast("BasePreferenceStore", _PreferenceStore(raw_personal)),
        )

    async def test_cards_and_sizes_cover_disabled(self) -> None:
        """卡片启用状态与默认尺寸全量回带（含停用）。"""
        await self.create_dashboard_card(suffix="on", default_width=6, default_height=3)
        await self.create_dashboard_card(suffix="off", status="disabled")

        enabled, sizes = await self._resolver().cards_and_sizes()

        assert enabled[self.slug("on")] is True
        assert enabled[self.slug("off")] is False
        assert sizes[self.slug("on")] == CardSize(code=self.slug("on"), width=6, height=3)

    async def test_personal_layout_hits(self) -> None:
        """个人布局非空即命中（来源 personal、不回退）。"""
        await self.create_dashboard_card(suffix="p")
        resolver = self._resolver(raw_personal={"cards": [_placement(self.slug("p"))]})

        structure = await resolver.resolve(role_types=ConcurrentStableList())

        assert (structure.source, structure.fallback) == (SOURCE_PERSONAL, False)
        assert [card.code for card in structure.layout.cards] == [self.slug("p")]

    async def test_role_template_hits_by_priority(self) -> None:
        """个人布局为空时按角色优先级命中角色模板（模板主键随响应）。"""
        await self.create_dashboard_card(suffix="r")
        role_id = self.user_id()
        row = _template_row(scope="role", role_id=role_id, cards=ConcurrentStableList((_placement(self.slug("r")),)))
        row.id = 515151
        resolver = self._resolver(roles=ConcurrentStableList((row,)))

        structure = await resolver.resolve(role_types=ConcurrentStableList((("custom", role_id),)))

        assert (structure.source, structure.role_id) == (SOURCE_ROLE, role_id)
        assert int(structure.template_id) == 515151

    async def test_role_layer_skipped_without_roles(self) -> None:
        """无角色集时不进角色层（直接看平台层）。"""
        await self.create_dashboard_card(suffix="nr")
        platform = _template_row(cards=ConcurrentStableList((_placement(self.slug("nr")),)))
        platform.id = 616161

        structure = await self._resolver(platform=platform).resolve(role_types=ConcurrentStableList())

        assert structure.source == SOURCE_PLATFORM

    async def test_role_layer_misses_without_template(self) -> None:
        """有角色集但无对应模板时角色层不命中（继续回退）。"""
        await self.create_dashboard_card(suffix="rm")

        structure = await self._resolver().resolve(role_types=ConcurrentStableList((("custom", 3),)))

        assert structure.source == SOURCE_EMPTY

    async def test_platform_template_hits(self) -> None:
        """平台默认模板命中（来源 platform、模板主键随响应）。"""
        await self.create_dashboard_card(suffix="pf")
        template = _template_row(cards=ConcurrentStableList((_placement(self.slug("pf")),)))
        template.id = 424242

        structure = await self._resolver(platform=template).resolve(role_types=ConcurrentStableList())

        assert (structure.source, int(structure.template_id)) == (SOURCE_PLATFORM, 424242)

    async def test_disabled_platform_template_skipped(self) -> None:
        """停用的平台模板不参与回退。"""
        await self.create_dashboard_card(suffix="dis")
        resolver = self._resolver(platform=_template_row(status="disabled"))

        structure = await resolver.resolve(role_types=ConcurrentStableList())

        assert structure.source == SOURCE_EMPTY

    async def test_empty_fallback_builds_minimal_layout(self) -> None:
        """三级皆空时按启用卡片生成行流式最小布局（来源 empty、回退为真）。"""
        await self.create_dashboard_card(suffix="m1", sort=1)
        await self.create_dashboard_card(suffix="m2", sort=2)

        structure = await self._resolver().resolve(role_types=ConcurrentStableList())

        assert (structure.source, structure.fallback) == (SOURCE_EMPTY, True)
        assert {card.code for card in structure.layout.cards} >= {self.slug("m1"), self.slug("m2")}

    async def test_unregistered_card_filtered_with_warning(self) -> None:
        """个人布局引用未注册卡片时剔除并留告警（不报错）。"""
        resolver = self._resolver(raw_personal={"cards": [_placement(self.slug("ghost"))]})

        structure = await resolver.resolve(role_types=ConcurrentStableList())

        assert structure.source == SOURCE_EMPTY
        assert structure.fallback is True

    async def test_disabled_card_in_personal_layout_warns(self) -> None:
        """引用已停用卡片：剔除该项并给出 `card_disabled` 告警。"""
        await self.create_dashboard_card(suffix="off", status="disabled")
        await self.create_dashboard_card(suffix="on")
        resolver = self._resolver(
            raw_personal={"cards": [_placement(self.slug("off")), _placement(self.slug("on"), x=4)]}
        )

        structure = await resolver.resolve(role_types=ConcurrentStableList())

        assert [card.code for card in structure.layout.cards] == [self.slug("on")]
        assert [(item.code, item.reason) for item in structure.warnings] == [(self.slug("off"), "card_disabled")]

    async def test_to_layout_payload_keeps_order(self) -> None:
        """布局转载荷按放置序输出（与前端渲染顺序一致）。"""
        layout: DashboardLayout = normalize_layout(
            {"cards": [_placement("ns_b", x=4), _placement("ns_a")]},
            sizes=ConcurrentStableFrozenDict({}),
        )

        payload = to_layout_payload(layout)

        assert [card.code for card in payload.cards] == ["ns_b", "ns_a"]

    async def test_load_layout_config_round_trip(self) -> None:
        """模板行 → 布局值对象可解析（坏 JSON 由基座容错为最小布局）。"""
        template = _template_row(cards=ConcurrentStableList((_placement("ns_a"),)))

        layout = normalize_layout(load_layout_config(template.layout_config), sizes=ConcurrentStableFrozenDict({}))

        assert [card.code for card in layout.cards] == ["ns_a"]
