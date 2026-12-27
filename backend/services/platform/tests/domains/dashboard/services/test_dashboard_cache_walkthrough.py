"""工作台布局与卡片读穿三防接入专项（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from bms_core.cache.base import CacheRegion, build_cache_key
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheGuardOptions
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.metrics.prometheus import PrometheusMetrics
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
from bms_platform.domains.dashboard.schemas.layout import DashboardLayoutStructure
from bms_platform.domains.dashboard.services.dashboard import CACHE_DOMAIN, DashboardService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3660)

_NO_ROLES: ConcurrentStableList[tuple[str, int]] = ConcurrentStableList()
_TENANT = "ns_tenant"


class _PreferenceStore:
    """个人布局偏好替身。"""

    def __init__(self) -> None:
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def get(self, key: str) -> object:
        """取配置。"""
        return self.values.get(key)

    async def set(self, key: str, value: object) -> None:
        """写配置。"""
        self.values.set(key, value)

    async def reset(self, key: str) -> bool:
        """清配置。"""
        if key not in self.values:
            return False
        self.values.delete(key)
        return True


class _RolePort:
    """角色读面替身（无直接角色）。"""

    async def roles_of_user(self, user_id: int) -> ConcurrentStableList[tuple[str, int]]:
        """无角色。"""
        del user_id
        return ConcurrentStableList()

    async def roles_by_ids(self, role_ids: ConcurrentStableList[int]) -> ConcurrentStableList[object]:
        """无摘要。"""
        del role_ids
        return ConcurrentStableList()


class _TodoPort:
    """待办角标替身。"""

    async def todo_count(self, user_id: int) -> BadgeCountView:
        """固定不可用。"""
        del user_id
        return BadgeCountView(available=False, reason="workflow_unavailable")


class _NotificationPort:
    """未读角标替身。"""

    async def unread_count(self, user_id: int) -> BadgeCountView:
        """固定计数。"""
        del user_id
        return BadgeCountView(count=5)


class _DatasetPort:
    """数据集探测替身。"""

    async def is_available(self, dataset_id: str) -> bool | None:
        """恒可用。"""
        del dataset_id
        return True


class TestDashboardCacheWalkthrough(PlatformTenantDbCase):
    """显式 dashboard 域键、脏内层 / 缺失信封、锁跳过、指标与并发。"""

    def _service(
        self,
        *,
        cache: CacheRegion | None = None,
        metrics: PrometheusMetrics | None = None,
        options: CacheGuardOptions | None = None,
    ) -> DashboardService:
        """构造工作台服务（真仓储 + 端口替身）。"""
        return DashboardService(
            session=self.session,
            uow=self.uow,
            cards=DashboardCardRepository(self.session),
            card_i18n=DashboardCardI18nRepository(self.session),
            templates=DashboardTemplateRepository(self.session),
            preferences=cast("BasePreferenceStore", _PreferenceStore()),
            roles=cast("RolePort", _RolePort()),
            todo=cast("TodoCountPort", _TodoPort()),
            notifications=cast("NotificationBadgePort", _NotificationPort()),
            datasets=cast("DatasetProbePort", _DatasetPort()),
            cache=cache or MemoryCacheRegion(domain=CACHE_DOMAIN),
            tenant=_TENANT,
            metrics=metrics,
            options=options,
        )

    async def test_explicit_domain_keys_and_dirty_or_missing_envelopes(self) -> None:
        """键落 dashboard 域；脏内层与缺失信封均正确重建。"""
        await self.create_dashboard_card(suffix="dash", sort=1)
        cache = MemoryCacheRegion(domain="generic")
        service = self._service(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.0),
        )
        user_id = self.user_id()
        version = await service.version()
        layout_key = build_cache_key(tenant=_TENANT, domain=CACHE_DOMAIN, business_key=f"layout:v{version}:{user_id}")
        cards_key = build_cache_key(tenant=_TENANT, domain=CACHE_DOMAIN, business_key=f"cards:v{version}:zh-CN")

        resolved = await service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN")
        assert resolved.source == "empty"
        assert isinstance(cache.get(layout_key), dict)
        assert isinstance(cache.get(cards_key), dict)
        layout_stored = cast("dict[str, object]", cache.get(layout_key))
        assert layout_stored["v"] == version
        assert layout_stored["missing"] is False

        for dirty in (
            {"v": version, "missing": False, "value": {"bad": "shape"}},
            {"v": version, "missing": False, "value": "not-a-list"},
            {"v": version, "missing": False, "value": [1, {"code": 1}]},
        ):
            cache.set(cards_key, dirty, 60)
            catalog = await service._catalog("zh-CN")
            assert any(item.code == self.slug("dash") for item in catalog)
            assert cache.get(cards_key) is None
        cache.set(cards_key, {"v": version, "missing": True}, 60)
        assert any(item.code == self.slug("dash") for item in await service._catalog("zh-CN"))

        for dirty in (
            {"v": version, "missing": False, "value": "x"},
            {"v": version, "missing": False, "value": {"bad": "shape"}},
        ):
            cache.set(layout_key, dirty, 60)
            rebuilt = await service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN")
            assert rebuilt.source == "empty"
            assert cache.get(layout_key) is None
        cache.set(layout_key, {"v": version, "missing": True}, 60)
        rebuilt_missing = await service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN")
        assert rebuilt_missing.source == "empty"

    async def test_lock_skip_fallback_and_metrics_domain(self) -> None:
        """互斥等待超时回源兜底且不写缓存；指标域 dashboard。"""
        await self.create_dashboard_card(suffix="lock", sort=1)
        cache = MemoryCacheRegion(domain="generic")
        metrics = PrometheusMetrics("platform")
        options = CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.0)
        service = self._service(cache=cache, metrics=metrics, options=options)
        user_id = self.user_id()
        version = await service.version()
        layout_lock = build_cache_key(
            tenant=_TENANT, domain=CACHE_DOMAIN, business_key=f"lock:layout:v{version}:{user_id}"
        )
        cards_lock = build_cache_key(tenant=_TENANT, domain=CACHE_DOMAIN, business_key=f"lock:cards:v{version}:zh-CN")
        assert await cache.aacquire_refill_lock(layout_lock, "holder", 60) is True
        assert await cache.aacquire_refill_lock(cards_lock, "holder", 60) is True
        resolved = await service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN")
        assert resolved.source == "empty"
        assert any(item.code == self.slug("lock") for item in resolved.available_cards)
        rendered, _content_type = metrics.render() or (b"", "")
        text = rendered.decode("utf-8")
        assert 'domain="dashboard"' in text
        assert 'result="lock_skip"' in text

    async def test_concurrent_layout_resolves_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同键并发首次未命中仅解析一次布局。"""
        cache = MemoryCacheRegion(domain="generic")
        service = self._service(cache=cache, options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.05))
        user_id = self.user_id()
        version = await service.version()
        cards_key = build_cache_key(tenant=_TENANT, domain=CACHE_DOMAIN, business_key=f"cards:v{version}:zh-CN")
        cache.set(cards_key, {"v": version, "missing": False, "value": []}, 60)
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0
        structure = DashboardLayoutStructure(
            layout=ConcurrentStableDict({"cards": []}),
            source="empty",
            role_id=0,
            template_id=0,
            fallback=True,
            warnings=ConcurrentStableList(),
        )

        async def _resolve(*, role_types: ConcurrentStableList[tuple[str, int]]) -> DashboardLayoutStructure:
            nonlocal calls
            del role_types
            calls += 1
            entered.set()
            await release.wait()
            return structure

        monkeypatch.setattr(service._resolver, "resolve", _resolve)
        first = asyncio.create_task(service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN"))
        await entered.wait()
        second = asyncio.create_task(service.resolve_layout(user_id=user_id, role_types=_NO_ROLES, locale="zh-CN"))
        release.set()
        results = await asyncio.gather(first, second)
        assert [item.source for item in results] == ["empty", "empty"]
        assert calls == 1
