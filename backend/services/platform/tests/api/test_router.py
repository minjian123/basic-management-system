"""平台路由聚合（Kiwi 3078）：统一前缀、关键业务路由登记与探针不重复挂载。

聚合路由由各域 `BaseRouter` 经服务级登记表统一挂到 `/api/v1`；探针（`/healthz` `/readyz`）由共享
应用基座挂载，不在此处重复登记（重复登记会让探针出现两份）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_platform.api.router import api_router
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3078)

# 每个域至少一条代表路径（缺一条说明该域路由没被聚合）
_REQUIRED_PATHS = (
    "/demos",
    "/plugins/aggregate",
    "/code/validate-sql",
    "/outbox/dead-letters",
    "/users",
    "/user-extensions",
    "/roles",
    "/menus",
    "/forms",
    "/businesses",
    "/actions",
    "/permissions",
    "/icons",
    "/configs",
    "/query-schemes",
    "/data-sources",
    "/option-sets",
    "/products",
    "/modules",
    "/releases",
    "/capability-grants",
    "/tenant-topologies",
    "/tenant-quotas/projections",
    "/scope-resource-types",
    "/tasks",
    "/jobs",
    "/i18n/locales",
    "/operation-logs",
    "/login-logs",
    "/audit/data-changes",
    "/archive/policies",
    "/recycle/items",
    "/form-design/layouts",
    "/dashboard/layout",
    "/help/articles",
    "/exports/{biz}",
    "/imports/{biz}/execute",
    "/txn/branches",
    "/profile/preferences",
    "/platform/internal/declarations",
    "/platform/internal/seeds/orchestrate",
    "/monitor/dependencies",
    "/monitor/grafana",
    "/monitor/cache/stats",
    "/monitor/cache/clean",
    "/monitor/cache/refresh",
    "/backup/tasks",
    "/backup/tasks/{task_id}",
    "/backup/tasks/{task_id}/run",
    "/backup/logs",
    "/backup/logs/{log_id}/restore-verify",
    "/platform/internal/backups/dispatch",
)


def _registered_paths() -> ConcurrentStableSet[str]:
    """聚合路由下已登记的业务路径（不含 `/api/v1` 前缀，前缀在挂载时统一加）。

    Returns:
        ConcurrentStableSet[str]: 路径集合。
    """
    paths: ConcurrentStableSet[str] = ConcurrentStableSet()
    for included in api_router.routes:
        router = getattr(included, "original_router", included)
        for route in getattr(router, "routes", ()):
            path = getattr(route, "path", "")
            if isinstance(path, str) and path:
                paths.add(path)
    return paths


class TestApiRouter(PlatformUnitCase):
    """服务级聚合路由清单。"""

    def test_all_routers_mounted_under_api_v1(self) -> None:
        """每个模块路由都以 `/api/v1` 为统一前缀挂载。"""
        prefixes = {getattr(getattr(item, "include_context", None), "prefix", "") for item in api_router.routes}

        assert prefixes == {"/api/v1"}
        assert len(api_router.routes) >= 70

    def test_required_domain_paths_registered(self) -> None:
        """每个域至少一条代表路径已登记（缺一条即聚合清单漏挂）。"""
        paths = _registered_paths()
        missing = [path for path in _REQUIRED_PATHS if path not in paths]

        assert not missing, f"聚合路由缺路径：{missing}"

    def test_probes_not_registered_here(self) -> None:
        """探针不由服务聚合路由登记（共享基座统一挂载，避免两份）。"""
        paths = _registered_paths()

        assert "/healthz" not in paths
        assert "/readyz" not in paths

    def test_no_duplicate_method_path_pairs(self) -> None:
        """「方法 + 路径」不重复登记（重复会让同请求命中两条路由）。"""
        pairs: ConcurrentStableSet[tuple[str, str]] = ConcurrentStableSet()
        duplicates: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        for included in api_router.routes:
            router = getattr(included, "original_router", included)
            for route in getattr(router, "routes", ()):
                path = getattr(route, "path", "")
                for method in getattr(route, "methods", ()) or ():
                    pair = (method, path)
                    if pair in pairs:
                        duplicates.append(pair)
                    pairs.add(pair)

        assert not duplicates, f"重复登记：{duplicates}"
        assert len(pairs) >= 150
