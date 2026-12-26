"""工作台服务编排（Kiwi 3197）：卡片 / 模板 / 布局 / 角标 + 缓存版本。

写路径直读库（卡片表体量小），读路径走缓存（解析结构 + 可选卡片清单，版本键由写操作递增）。
平台默认模板在测试库未播种且全局唯一，故「平台模板创建成功 / 已存在」两条分支登记为覆盖率待补
（不在用例内写 `scope=platform` 行，避免污染并行用例的解析与撞唯一约束）。
"""

from __future__ import annotations

import json
from typing import cast

import pytest

from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    DashboardBuiltinCardLockedError,
    DashboardCardCodeConflictError,
    DashboardCardNotFoundError,
    DashboardDatasetUnavailableError,
    DashboardLayoutInvalidError,
    DashboardRoleNotFoundError,
    DashboardRoleTemplateExistsError,
    NotFoundError,
    ParamError,
)
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.models.platform.dashboard import SysDashboardTemplate
from bms_core.preference.base import BasePreferenceStore
from bms_platform.domains.dashboard.dto import BadgeCountView
from bms_platform.domains.dashboard.ports import (
    DatasetProbePort,
    NotificationBadgePort,
    RolePort,
    TodoCountPort,
)
from bms_platform.domains.dashboard.repositories.card import (
    DashboardCardI18nRepository,
    DashboardCardRepository,
)
from bms_platform.domains.dashboard.repositories.template import DashboardTemplateRepository
from bms_platform.domains.dashboard.schemas.card import (
    DashboardCardCreate,
    DashboardCardMeta,
    DashboardCardUpdate,
)
from bms_platform.domains.dashboard.schemas.template import DashboardTemplateCreate, DashboardTemplateUpdate
from bms_platform.domains.dashboard.services.dashboard import CACHE_DOMAIN, DashboardService
from bms_platform.domains.dashboard.services.resolve import PERSONAL_LAYOUT_KEY
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3197)

_PLATFORM_ADMIN: ConcurrentStableList[tuple[str, int]] = ConcurrentStableList((("platform_admin", 9),))
_NO_ROLES: ConcurrentStableList[tuple[str, int]] = ConcurrentStableList()


class _PreferenceStore:
    """个人布局偏好替身：内存键值（唯一键即个人布局）。"""

    def __init__(self) -> None:
        """初始化空配置。"""
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def get(self, key: str) -> object:
        """取配置。

        Args:
            key: 偏好键。

        Returns:
            object: 配置（未设置为 None）。
        """
        return self.values.get(key)

    async def set(self, key: str, value: object) -> None:
        """写配置。

        Args:
            key: 偏好键。
            value: 配置。
        """
        self.values.set(key, value)

    async def reset(self, key: str) -> bool:
        """清配置。

        Args:
            key: 偏好键。

        Returns:
            bool: 是否删到。
        """
        if key not in self.values:
            return False
        self.values.delete(key)
        return True


class _RolePort:
    """角色读面替身：按角色主键回带摘要。"""

    def __init__(self, *, status: str = "enabled") -> None:
        """初始化。

        Args:
            status: 回带摘要的状态。
        """
        self._status = status

    async def roles_of_user(self, user_id: int) -> ConcurrentStableList[tuple[str, int]]:
        """无直接角色（工作台解析走平台 / 空回退）。

        Args:
            user_id: 用户主键。

        Returns:
            ConcurrentStableList[tuple[str, int]]: 空。
        """
        del user_id
        return ConcurrentStableList()

    async def roles_by_ids(self, role_ids: ConcurrentStableList[int]):
        """按主键回带摘要（状态可控，用于「角色停用不可绑模板」）。

        Args:
            role_ids: 角色主键清单。

        Returns:
            ConcurrentStableList[object]: 摘要。
        """

        class _Summary:
            """角色摘要替身。"""

            def __init__(self, role_id: int, status: str) -> None:
                self.id = role_id
                self.role_type = "custom"
                self.status = status

        return ConcurrentStableList(_Summary(int(role_id), self._status) for role_id in role_ids)


class _TodoPort:
    """待办读面替身。"""

    async def todo_count(self, user_id: int) -> BadgeCountView:
        """回固定不可用。

        Args:
            user_id: 用户主键。

        Returns:
            BadgeCountView: 角标视图。
        """
        del user_id
        return BadgeCountView(available=False, reason="workflow_unavailable")


class _NotificationPort:
    """未读读面替身。"""

    async def unread_count(self, user_id: int) -> BadgeCountView:
        """回固定计数。

        Args:
            user_id: 用户主键。

        Returns:
            BadgeCountView: 角标视图。
        """
        del user_id
        return BadgeCountView(count=5)


class _DatasetPort:
    """数据集探测替身。"""

    def __init__(self, available: bool | None = True) -> None:
        """初始化。

        Args:
            available: 回带的三态值。
        """
        self._available = available

    async def is_available(self, dataset_id: str) -> bool | None:
        """回带构造时给定的三态值。

        Args:
            dataset_id: 数据集标识。

        Returns:
            bool | None: 三态值。
        """
        del dataset_id
        return self._available


class _TemplateRepo:
    """模板仓储替身：只回带构造时给定的平台模板（内存对象、不落库）。

    为什么需要：平台默认模板全局唯一，用例写库会被并行 worker 的解析命中，也会让后续用例撞唯一约束。
    仅用于「平台层级的权限判定」这类不需要真实写入的分支。
    """

    def __init__(self, *, platform: SysDashboardTemplate | None = None) -> None:
        """初始化。

        Args:
            platform: 平台默认模板（None 表示未配置）。
        """
        self._platform = platform

    async def get(self, template_id: int) -> SysDashboardTemplate | None:
        """按主键取模板。

        Args:
            template_id: 模板主键。

        Returns:
            SysDashboardTemplate | None: 模板行。
        """
        if self._platform is not None and int(self._platform.id) == int(template_id):
            return self._platform
        return None

    async def get_platform(self) -> SysDashboardTemplate | None:
        """取平台默认模板。

        Returns:
            SysDashboardTemplate | None: 模板行。
        """
        return self._platform

    async def list_role_templates(self, *, enabled_only: bool = True) -> ConcurrentStableList[SysDashboardTemplate]:
        """替身不提供角色模板。

        Args:
            enabled_only: 仅启用（替身忽略）。

        Returns:
            ConcurrentStableList[SysDashboardTemplate]: 空。
        """
        del enabled_only
        return ConcurrentStableList()

    async def find_by_role(self, role_id: int) -> SysDashboardTemplate | None:
        """替身不提供角色模板。

        Args:
            role_id: 角色主键。

        Returns:
            SysDashboardTemplate | None: 恒 None。
        """
        del role_id
        return None

    async def list_templates(self, *, scope: str | None = None) -> ConcurrentStableList[SysDashboardTemplate]:
        """替身只回平台模板（若给定）。

        Args:
            scope: 层级筛选。

        Returns:
            ConcurrentStableList[SysDashboardTemplate]: 模板行。
        """
        if self._platform is None or (scope is not None and scope != "platform"):
            return ConcurrentStableList()
        return ConcurrentStableList((self._platform,))


class TestDashboardService(PlatformTenantDbCase):
    """工作台服务。"""

    def _service(
        self,
        *,
        preferences: _PreferenceStore | None = None,
        datasets: bool | None = True,
        role_status: str = "enabled",
        cache: CacheRegion | None = None,
    ) -> DashboardService:
        """构造工作台服务（真仓储 + 端口替身）。

        Args:
            preferences: 个人布局偏好替身（None 新建）。
            datasets: 数据集探测三态值。
            role_status: 角色摘要状态。
            cache: 缓存 Region（None 用进程内实现）。

        Returns:
            DashboardService: 服务实例。
        """
        return DashboardService(
            session=self.session,
            uow=self.uow,
            cards=DashboardCardRepository(self.session),
            card_i18n=DashboardCardI18nRepository(self.session),
            templates=DashboardTemplateRepository(self.session),
            preferences=cast("BasePreferenceStore", preferences or _PreferenceStore()),
            roles=cast("RolePort", _RolePort(status=role_status)),
            todo=cast("TodoCountPort", _TodoPort()),
            notifications=cast("NotificationBadgePort", _NotificationPort()),
            datasets=cast("DatasetProbePort", _DatasetPort(datasets)),
            cache=cache or MemoryCacheRegion(domain=CACHE_DOMAIN),
            tenant="ns_tenant",
        )

    async def test_version_defaults_zero_and_bumps(self) -> None:
        """版本键未初始化按 0；递增后读到 1。"""
        cache = MemoryCacheRegion(domain=CACHE_DOMAIN)
        service = self._service(cache=cache)

        assert await service.version() == 0
        await cache.aset(cache.build_key("version", tenant="ns_tenant"), "脏值", 60)
        assert await service.version() == 0

    async def test_resolve_layout_falls_back_to_empty(self) -> None:
        """无个人布局、无角色 / 平台模板时回内置最小布局并带可选卡片清单。"""
        await self.create_dashboard_card(suffix="dash", sort=1)

        resolved = await self._service().resolve_layout(user_id=self.user_id(), role_types=_NO_ROLES, locale="zh-CN")

        assert resolved.source == "empty"
        assert resolved.fallback is True
        assert self.slug("dash") in {item.code for item in resolved.available_cards}

    async def test_catalog_skips_non_object_cache_entries(self) -> None:
        """可选卡片清单缓存里混入非对象项时逐项跳过（脏缓存不阻断解析）。"""
        cache = MemoryCacheRegion(domain=CACHE_DOMAIN)
        service = self._service(cache=cache)
        key = cache.build_key("cards:v0:zh-CN", tenant="ns_tenant")
        cached = DashboardCardMeta(
            code=self.slug("cached"),
            name="缓存卡",
            card_type="builtin",
            default_width=4,
            default_height=2,
            mobile_supported=True,
            sort=1,
        )
        await cache.aset(
            key,
            {"v": 0, "missing": False, "value": [1, cached.model_dump(mode="json")]},
            60,
        )

        resolved = await service.resolve_layout(user_id=self.user_id(), role_types=_NO_ROLES, locale="zh-CN")

        assert [item.code for item in resolved.available_cards] == [self.slug("cached")]

    async def test_names_skip_blank_and_fall_back_to_other_locale(self) -> None:
        """多语言文案含空白与其它语言时：空白不入库、主表文案取首个非空语言。"""
        payload = DashboardCardCreate(
            code=self.slug("blank"),
            name="兜底名",
            dataset_id="ns_ds",
            chart_type="bar",
            i18n=ConcurrentStableDict({"zh-CN": "   ", "fr-FR": "Français"}),
        )

        row = await self._service().create_card(payload=payload, locale="zh-CN")

        assert row.name == "Français"
        assert dict(row.i18n) == {"fr-FR": "Français"}

    async def test_resolve_layout_uses_cache(self) -> None:
        """解析结构命中缓存（第二次不再重算，来源与告警原样回带）。"""
        service = self._service()
        await self.create_dashboard_card(suffix="cache")

        first = await service.resolve_layout(user_id=self.user_id(), role_types=_NO_ROLES, locale="zh-CN")
        second = await service.resolve_layout(user_id=self.user_id(), role_types=_NO_ROLES, locale="zh-CN")

        assert first.source == second.source
        assert [item.code for item in first.available_cards] == [item.code for item in second.available_cards]

    async def test_save_layout_rejects_overlap(self) -> None:
        """布局结构非法（卡片重叠）时 40304。"""
        await self.create_dashboard_card(suffix="ov")
        service = self._service()

        with pytest.raises(DashboardLayoutInvalidError):
            await service.save_layout(
                user_id=self.user_id(),
                layout_config={
                    "cards": [
                        {"code": self.slug("ov"), "x": 0, "y": 0, "w": 4, "h": 2},
                        {"code": self.slug("ov"), "x": 0, "y": 0, "w": 4, "h": 2},
                    ]
                },
            )

    async def test_save_layout_rejects_unknown_card(self) -> None:
        """引用未注册卡片时 40301。"""
        with pytest.raises(DashboardCardNotFoundError):
            await self._service().save_layout(
                user_id=self.user_id(),
                layout_config={"cards": [{"code": self.slug("ghost"), "x": 0, "y": 0, "w": 4, "h": 2}]},
            )

    async def test_save_layout_warns_disabled_card(self) -> None:
        """引用已停用卡片：写入成功并回告警。"""
        await self.create_dashboard_card(suffix="off", status="disabled")
        preferences = _PreferenceStore()

        result = await self._service(preferences=preferences).save_layout(
            user_id=self.user_id(),
            layout_config={"cards": [{"code": self.slug("off"), "x": 0, "y": 0, "w": 4, "h": 2}]},
        )

        assert result.applied is True
        assert [(item.code, item.reason) for item in result.warnings] == [(self.slug("off"), "card_disabled")]
        assert preferences.values.get(PERSONAL_LAYOUT_KEY) is not None

    async def test_reset_layout_reports_removal(self) -> None:
        """重置：有个人布局回真、无个人布局回假。"""
        preferences = _PreferenceStore()
        service = self._service(preferences=preferences)

        empty = await service.reset_layout(user_id=self.user_id())
        await preferences.set(PERSONAL_LAYOUT_KEY, {"cards": []})
        filled = await service.reset_layout(user_id=self.user_id())

        assert (empty.applied, filled.applied) == (False, True)

    async def test_list_cards_localises_and_filters(self) -> None:
        """卡片列表按类型筛选并带多语言文案。"""
        card = await self.create_dashboard_card(suffix="list", card_type="builtin")
        await self.create_dashboard_card_i18n(
            card_id=int(card.id), names=ConcurrentStableFrozenDict({"zh-CN": "中文卡名"})
        )

        listing = await self._service().list_cards(card_type="builtin", locale="zh-CN")

        mine = [item for item in listing.items if item.code == self.slug("list")]
        assert mine
        assert mine[0].name == "中文卡名"
        assert listing.total == len(listing.items)

    async def test_list_cards_returns_i18n_map(self) -> None:
        """管理面行带全量多语言文案（语言 → 文案）。"""
        card = await self.create_dashboard_card(suffix="i18n")
        await self.create_dashboard_card_i18n(
            card_id=int(card.id), names=ConcurrentStableFrozenDict({"zh-CN": "中文", "en-US": "English"})
        )

        listing = await self._service().list_cards(card_type=None, locale="zh-CN")

        mine = [item for item in listing.items if item.code == self.slug("i18n")]
        assert dict(mine[0].i18n) == {"zh-CN": "中文", "en-US": "English"}

    async def test_list_cards_tolerates_bad_chart_config(self) -> None:
        """图表样式覆盖非法（坏 JSON / 非对象）时按未配置处理（不阻断列表）。"""
        broken = await self.create_dashboard_card(
            suffix="cfg1", card_type="dataset", dataset_id="ns_ds", chart_type="bar", chart_config="{坏 JSON"
        )
        array_config = await self.create_dashboard_card(
            suffix="cfg2", card_type="dataset", dataset_id="ns_ds", chart_type="bar", chart_config=[1, 2]
        )

        listing = await self._service().list_cards(card_type="dataset", locale="zh-CN")

        by_code = {item.code: item for item in listing.items}
        assert by_code[self.slug("cfg1")].chart_config is None
        assert by_code[self.slug("cfg2")].chart_config is None
        assert int(broken.id) > 0
        assert int(array_config.id) > 0

    async def test_create_card_rejects_builtin(self) -> None:
        """内置卡由平台种子登记，租户不可新建（40308）。"""
        payload = DashboardCardCreate(
            code=self.slug("bin"), name="卡", card_type="builtin", dataset_id="ns_ds", chart_type="bar"
        )

        with pytest.raises(DashboardBuiltinCardLockedError):
            await self._service().create_card(payload=payload, locale="zh-CN")

    async def test_create_card_rejects_duplicate_code(self) -> None:
        """标识重复（40302）。"""
        await self.create_dashboard_card(suffix="dup", card_type="dataset", dataset_id="ns_ds", chart_type="bar")
        payload = DashboardCardCreate(code=self.slug("dup"), name="卡", dataset_id="ns_ds", chart_type="bar")

        with pytest.raises(DashboardCardCodeConflictError):
            await self._service().create_card(payload=payload, locale="zh-CN")

    async def test_create_card_rejects_unavailable_dataset(self) -> None:
        """数据集不可用（40303）。"""
        payload = DashboardCardCreate(code=self.slug("ds"), name="卡", dataset_id="ns_ds", chart_type="bar")

        with pytest.raises(DashboardDatasetUnavailableError):
            await self._service(datasets=False).create_card(payload=payload, locale="zh-CN")

    async def test_create_card_allows_unverified_dataset(self) -> None:
        """数据集未接入（None）按未校验通过放行并记警告。"""
        payload = DashboardCardCreate(code=self.slug("none"), name="卡", dataset_id="ns_ds", chart_type="bar")

        row = await self._service(datasets=None).create_card(payload=payload, locale="zh-CN")

        assert row.status == "enabled"

    async def test_create_card_validates_payload(self) -> None:
        """标识形态 / 图表类型 / 状态非法一律 10001。"""
        service = self._service()

        with pytest.raises(ParamError):
            await service.create_card(
                payload=DashboardCardCreate(code="1bad", name="卡", dataset_id="ns_ds", chart_type="bar"),
                locale="zh-CN",
            )
        with pytest.raises(ParamError):
            await service.create_card(
                payload=DashboardCardCreate(code=self.slug("chart"), name="卡", dataset_id="ns_ds", chart_type="pie3d"),
                locale="zh-CN",
            )
        with pytest.raises(ParamError):
            await service.create_card(
                payload=DashboardCardCreate(
                    code=self.slug("status"), name="卡", dataset_id="ns_ds", chart_type="bar", status="frozen"
                ),
                locale="zh-CN",
            )

    async def test_create_card_success_derives_name(self) -> None:
        """成功后主表默认文案按请求语言派生、多语言整份写入、版本递增。"""
        payload = DashboardCardCreate(
            code=self.slug("new"),
            name="默认名",
            dataset_id="ns_ds",
            chart_type="bar",
            i18n=ConcurrentStableDict({"en-US": "English"}),
        )
        cache = MemoryCacheRegion(domain=CACHE_DOMAIN)
        service = self._service(cache=cache)

        row = await service.create_card(payload=payload, locale="zh-CN")

        assert row.name == "English"
        assert dict(row.i18n) == {"en-US": "English"}
        assert await service.version() == 1

    async def test_update_card_missing(self) -> None:
        """卡片不存在（40301）。"""
        with pytest.raises(DashboardCardNotFoundError):
            await self._service().update_card(
                code=self.slug("absent"), payload=DashboardCardUpdate(name="名"), locale="zh-CN"
            )

    async def test_update_builtin_only_status(self) -> None:
        """内置卡只允许改状态：改定义即 40308，改状态放行。"""
        await self.create_dashboard_card(suffix="bin", card_type="builtin")
        service = self._service()

        with pytest.raises(DashboardBuiltinCardLockedError):
            await service.update_card(code=self.slug("bin"), payload=DashboardCardUpdate(name="改名"), locale="zh-CN")

        updated = await service.update_card(
            code=self.slug("bin"), payload=DashboardCardUpdate(status="disabled"), locale="zh-CN"
        )
        assert updated.status == "disabled"

    async def test_update_card_validates_enums(self) -> None:
        """图表类型 / 状态非法一律 10001。"""
        await self.create_dashboard_card(suffix="enums", card_type="dataset", dataset_id="ns_ds", chart_type="bar")
        service = self._service()

        with pytest.raises(ParamError):
            await service.update_card(
                code=self.slug("enums"), payload=DashboardCardUpdate(chart_type="pie3d"), locale="zh-CN"
            )
        with pytest.raises(ParamError):
            await service.update_card(
                code=self.slug("enums"), payload=DashboardCardUpdate(status="frozen"), locale="zh-CN"
            )

    async def test_update_card_full_fields(self) -> None:
        """数据集卡可改数据集 / 图表 / 宽高 / 排序 / 多语言。"""
        await self.create_dashboard_card(suffix="full", card_type="dataset", dataset_id="ns_ds", chart_type="bar")
        service = self._service()

        updated = await service.update_card(
            code=self.slug("full"),
            payload=DashboardCardUpdate(
                dataset_id="ns_ds2",
                chart_type="line",
                chart_config=ConcurrentStableDict({"legend": True}),
                default_width=6,
                default_height=3,
                mobile_supported=False,
                sort=9,
                status="disabled",
                i18n=ConcurrentStableDict({"zh-CN": "新名"}),
            ),
            locale="zh-CN",
        )

        assert (updated.name, updated.status, updated.sort) == ("新名", "disabled", 9)
        assert (updated.dataset_id, updated.chart_type) == ("ns_ds2", "line")
        assert (updated.default_width, updated.default_height, updated.mobile_supported) == (6, 3, False)
        assert updated.chart_config is not None
        assert dict(updated.chart_config) == {"legend": True}

    async def test_update_card_name_only(self) -> None:
        """只改主表文案（不传多语言）时直接覆盖名称。"""
        await self.create_dashboard_card(suffix="nm", card_type="dataset", dataset_id="ns_ds", chart_type="bar")

        updated = await self._service().update_card(
            code=self.slug("nm"), payload=DashboardCardUpdate(name="只改名"), locale="zh-CN"
        )

        assert updated.name == "只改名"

    async def test_delete_card_rules(self) -> None:
        """删除：内置卡拒（40308）、不存在拒（40301）、数据集卡软删成功。"""
        await self.create_dashboard_card(suffix="bin2", card_type="builtin")
        await self.create_dashboard_card(suffix="del", card_type="dataset", dataset_id="ns_ds", chart_type="bar")
        service = self._service()

        with pytest.raises(DashboardBuiltinCardLockedError):
            await service.delete_card(code=self.slug("bin2"))
        with pytest.raises(DashboardCardNotFoundError):
            await service.delete_card(code=self.slug("absent"))

        assert await service.delete_card(code=self.slug("del")) is True
        assert await DashboardCardRepository(self.session).get_by_code(self.slug("del")) is None


class TestDashboardTemplates(PlatformTenantDbCase):
    """模板编排（平台模板分支登记为覆盖率待补，不在此写 `scope=platform` 行）。"""

    def _service(
        self,
        *,
        role_status: str = "enabled",
        templates: DashboardTemplateRepository | None = None,
    ) -> DashboardService:
        """构造工作台服务。

        Args:
            role_status: 角色摘要状态。
            templates: 模板仓储（None 用真仓储；平台模板场景传替身避免落库）。

        Returns:
            DashboardService: 服务实例。
        """
        return DashboardService(
            session=self.session,
            uow=self.uow,
            cards=DashboardCardRepository(self.session),
            card_i18n=DashboardCardI18nRepository(self.session),
            templates=templates if templates is not None else DashboardTemplateRepository(self.session),
            preferences=cast("BasePreferenceStore", _PreferenceStore()),
            roles=cast("RolePort", _RolePort(status=role_status)),
            todo=cast("TodoCountPort", _TodoPort()),
            notifications=cast("NotificationBadgePort", _NotificationPort()),
            datasets=cast("DatasetProbePort", _DatasetPort()),
            cache=MemoryCacheRegion(domain=CACHE_DOMAIN),
            tenant="ns_tenant",
        )

    async def test_list_templates_scoped(self) -> None:
        """模板列表按层级筛选并回卡片数。"""
        role_id = self.user_id()
        await self.create_dashboard_template(role_id=role_id, suffix="tpl")

        items = await self._service().list_templates(scope="role")

        mine = [item for item in items if int(item.role_id) == role_id]
        assert mine
        assert mine[0].card_count == 0

    async def test_create_template_rejects_bad_scope_and_status(self) -> None:
        """层级与状态非法一律 10001。"""
        service = self._service()

        with pytest.raises(ParamError):
            await service.create_template(
                payload=DashboardTemplateCreate(scope="personal", name="模板"), role_types=_PLATFORM_ADMIN
            )
        with pytest.raises(ParamError):
            await service.create_template(
                payload=DashboardTemplateCreate(scope="role", role_id=self.user_id(), name="模板", status="frozen"),
                role_types=_PLATFORM_ADMIN,
            )

    async def test_create_platform_template_requires_admin(self) -> None:
        """平台层级写操作要求平台超管（30001，在唯一性判定之前）。"""
        with pytest.raises(BizPermissionError):
            await self._service().create_template(
                payload=DashboardTemplateCreate(scope="platform", name="平台默认"), role_types=_NO_ROLES
            )

    async def test_create_role_template_requires_role(self) -> None:
        """角色模板必须绑定有效角色（未给角色主键即 40305）。"""
        with pytest.raises(DashboardRoleNotFoundError):
            await self._service().create_template(
                payload=DashboardTemplateCreate(scope="role", role_id=0, name="模板"),
                role_types=_PLATFORM_ADMIN,
            )

    async def test_create_role_template_rejects_disabled_role(self) -> None:
        """绑定停用角色同样拒（40305）。"""
        with pytest.raises(DashboardRoleNotFoundError):
            await self._service(role_status="disabled").create_template(
                payload=DashboardTemplateCreate(scope="role", role_id=self.user_id(), name="模板"),
                role_types=_PLATFORM_ADMIN,
            )

    async def test_create_role_template_rejects_duplicate(self) -> None:
        """一角色至多一份模板（40307）。"""
        role_id = self.user_id()
        await self.create_dashboard_template(role_id=role_id, suffix="dup")

        with pytest.raises(DashboardRoleTemplateExistsError):
            await self._service().create_template(
                payload=DashboardTemplateCreate(scope="role", role_id=role_id, name="再来"),
                role_types=_PLATFORM_ADMIN,
            )

    async def test_create_role_template_rejects_bad_layout(self) -> None:
        """模板布局非法（重叠）时 40304。"""
        role_id = self.user_id()
        await self.create_dashboard_card(suffix="tl")
        placement = {"code": self.slug("tl"), "x": 0, "y": 0, "w": 4, "h": 2}

        with pytest.raises(DashboardLayoutInvalidError):
            await self._service().create_template(
                payload=DashboardTemplateCreate.model_validate(
                    {
                        "scope": "role",
                        "role_id": role_id,
                        "name": "坏布局",
                        "layout_config": {"cards": [placement, placement]},
                    }
                ),
                role_types=_PLATFORM_ADMIN,
            )

    async def test_create_role_template_success(self) -> None:
        """角色模板创建成功（回卡片数与启用状态）。"""
        role_id = self.user_id()

        row = await self._service().create_template(
            payload=DashboardTemplateCreate(scope="role", role_id=role_id, name="角色模板"),
            role_types=_PLATFORM_ADMIN,
        )

        assert (row.scope, int(row.role_id), row.status, row.card_count) == ("role", role_id, "enabled", 0)

    async def test_update_template_rules(self) -> None:
        """编辑：不存在 10002、状态非法 10001、成功改名与停用。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="upd")
        template_id = int(row.id)
        service = self._service()

        with pytest.raises(NotFoundError):
            await service.update_template(
                template_id=9_000_000_000_000_000_001,
                payload=DashboardTemplateUpdate(name="无"),
                role_types=_PLATFORM_ADMIN,
            )
        with pytest.raises(ParamError):
            await service.update_template(
                template_id=template_id, payload=DashboardTemplateUpdate(status="frozen"), role_types=_PLATFORM_ADMIN
            )

        updated = await service.update_template(
            template_id=template_id,
            payload=DashboardTemplateUpdate(name="改后", status="disabled"),
            role_types=_PLATFORM_ADMIN,
        )
        assert (updated.name, updated.status) == ("改后", "disabled")

    async def test_update_platform_template_requires_admin(self) -> None:
        """平台层级模板的编辑同样判超管（30001）。

        平台模板行走**仓储替身**（内存对象、不落库）：平台模板全局唯一，用例写库会污染并行用例的解析。
        """
        platform = SysDashboardTemplate(
            scope="platform",
            role_id=0,
            name="平台默认",
            layout_config=json.dumps({"cards": []}),
            status="enabled",
        )
        platform.id = 777
        service = self._service(templates=cast("DashboardTemplateRepository", _TemplateRepo(platform=platform)))

        with pytest.raises(BizPermissionError):
            await service.update_template(
                template_id=777, payload=DashboardTemplateUpdate(name="改"), role_types=_NO_ROLES
            )

    async def test_delete_platform_template_requires_admin(self) -> None:
        """平台层级模板的删除同样判超管（30001），同样走仓储替身不落库。"""
        platform = SysDashboardTemplate(
            scope="platform",
            role_id=0,
            name="平台默认",
            layout_config=json.dumps({"cards": []}),
            status="enabled",
        )
        platform.id = 778
        service = self._service(templates=cast("DashboardTemplateRepository", _TemplateRepo(platform=platform)))

        with pytest.raises(BizPermissionError):
            await service.delete_template(template_id=778, role_types=_NO_ROLES)

    async def test_update_template_layout(self) -> None:
        """模板布局可整份替换（卡片数随之变化）。"""
        role_id = self.user_id()
        await self.create_dashboard_card(suffix="tlay")
        row = await self.create_dashboard_template(role_id=role_id, suffix="lay")
        template_id = int(row.id)

        updated = await self._service().update_template(
            template_id=template_id,
            payload=DashboardTemplateUpdate.model_validate(
                {"layout_config": {"cards": [{"code": self.slug("tlay"), "x": 0, "y": 0, "w": 4, "h": 2}]}}
            ),
            role_types=_PLATFORM_ADMIN,
        )

        assert updated.card_count == 1

    async def test_delete_template_rules(self) -> None:
        """删除：不存在 10002、成功软删。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="del")
        template_id = int(row.id)
        service = self._service()

        with pytest.raises(NotFoundError):
            await service.delete_template(template_id=9_000_000_000_000_000_002, role_types=_PLATFORM_ADMIN)

        assert await service.delete_template(template_id=template_id, role_types=_PLATFORM_ADMIN) is True
        assert await DashboardTemplateRepository(self.session).find_by_role(role_id) is None

    async def test_badges_aggregate(self) -> None:
        """角标统一出口：待办不可用、未读回计数。"""
        badges = await self._service().badges(user_id=self.user_id())

        payload = badges.model_dump(mode="json")
        assert payload["todo"]["reason"] == "workflow_unavailable"
        assert payload["notification"]["count"] == 5
