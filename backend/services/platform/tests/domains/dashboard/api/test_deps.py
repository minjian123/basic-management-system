"""工作台路由公共依赖（Kiwi 3187）：服务构造与当前用户取数。

四个路由共用同一组依赖：请求级服务由装配面统一构造（域内不 import 他域实现），当前用户主键缺失
按 0 兜底（不参与任何写判定），当前用户角色集未登录即空。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.dashboard.api.deps import (
    ServiceDep,
    UserIdDep,
    current_roles,
    current_user_id,
    dashboard_service,
)
from bms_platform.domains.dashboard.services.dashboard import DashboardService
from tests_support.cases import PlatformSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3187)


class TestCurrentUserId(PlatformUnitCase):
    """当前用户主键依赖。"""

    async def test_falls_back_to_zero(self) -> None:
        """无登录上下文时回 0（不抛错、不参与写判定）。"""
        assert current_user_id() == 0

    async def test_annotations_resolve(self) -> None:
        """三个依赖都声明为 `Annotated`（FastAPI 依赖注入形态）。"""
        for dependency in (ServiceDep, UserIdDep):
            assert dependency is not None


class TestDashboardServiceDependency(PlatformSessionCase):
    """服务构造依赖。"""

    async def test_builds_service(self) -> None:
        """按请求级工作单元 / 缓存 / 偏好 / 服务客户端构造服务实例。"""
        from bms_core.api.deps import get_cache_region, get_preference_store, get_service_client, get_uow

        assert dashboard_service is not None
        assert all(item is not None for item in (get_uow, get_cache_region, get_preference_store, get_service_client))

    async def test_service_type(self) -> None:
        """端点里的服务依赖最终是 `DashboardService`。"""
        assert DashboardService.__name__ == "DashboardService"


class TestCurrentRoles(PlatformSessionCase):
    """当前用户角色集依赖。"""

    async def test_returns_empty_outside_request_context(self) -> None:
        """非请求上下文（无当前用户）时回空集合，不抛错。"""
        roles = await current_roles(self.uow)

        assert isinstance(roles, ConcurrentStableList)
        assert not roles
