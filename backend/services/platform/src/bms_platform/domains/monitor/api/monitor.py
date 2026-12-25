"""系统监控管理面端点：`/api/v1/monitor`（依赖状态 / Grafana 入口 / 缓存管理）。

- **鉴权**：模块级 `require_auth` + 端点级 `monitor:view`（读取）或 `monitor:cache`（缓存清理 / 刷新）；
- **审计**：读取端点声明 `audit_read`（统计 / 依赖状态 / Grafana 入口），写方法由操作日志中间件自动留痕；
- **缓存管理**：统计只读；清理 / 刷新经 `MonitorCacheService`（白名单 + 持久状态硬拒绝 + 互斥锁防击穿）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from bms_core.api.base import BaseRouter, require_auth
from bms_core.api.deps import get_config_source, get_distributed_lock, get_health_check_registry, get_metrics
from bms_core.config.base import BaseConfigSource
from bms_core.health.base import BaseHealthCheckRegistry
from bms_core.lock.base import BaseDistributedLock
from bms_core.metrics.base import BaseMetrics
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_platform.domains.monitor.schemas.cache import (
    MonitorCacheCleanRequest,
    MonitorCacheCleanView,
    MonitorCacheRefreshRequest,
    MonitorCacheRefreshView,
    MonitorCacheStatsView,
)
from bms_platform.domains.monitor.schemas.monitor import MonitorDependenciesView, MonitorGrafanaView
from bms_platform.domains.monitor.services.cache import MonitorCacheService
from bms_platform.domains.monitor.services.monitor import MonitorDependencyService, MonitorGrafanaService

__all__ = ["router"]

router = BaseRouter(
    key="monitor",
    prefix="/monitor",
    tags=["monitor"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_VIEW = Depends(require_permission("monitor:view"))
_REQUIRE_CACHE = Depends(require_permission("monitor:cache"))

RegistryDep = Annotated[BaseHealthCheckRegistry, Depends(get_health_check_registry)]
ConfigSourceDep = Annotated[BaseConfigSource, Depends(get_config_source)]
LockDep = Annotated[BaseDistributedLock, Depends(get_distributed_lock)]
MetricsDep = Annotated[BaseMetrics, Depends(get_metrics)]


@router.get("/dependencies", dependencies=[_REQUIRE_VIEW])
async def get_dependencies(request: Request, registry: RegistryDep) -> ApiResponse[MonitorDependenciesView]:
    """依赖状态查询（DB / Redis / MinIO 及既有 catalog 等非必需项）。

    需要 `monitor:view` 权限；单项失败按项返回不使整个请求 5xx。

    Args:
        request: 请求对象（声明读取审计）。
        registry: 应用装配的健康检查注册表。

    Returns:
        ApiResponse[MonitorDependenciesView]: 统一响应，data 为依赖状态视图。
    """
    request.scope.setdefault("state", {})["audit_read"] = True  # type: ignore[index]
    return ApiResponse.ok(await MonitorDependencyService(registry).query())


@router.get("/grafana", dependencies=[_REQUIRE_VIEW])
async def get_grafana(request: Request, config_source: ConfigSourceDep) -> ApiResponse[MonitorGrafanaView]:
    """Grafana 入口配置解析（启用 / 未启用与原因；敏感值不返回）。

    需要 `monitor:view` 权限。

    Args:
        request: 请求对象（声明读取审计）。
        config_source: 系统参数取数来源（租户值优先，缺失 / 非法回落 `[monitor]`）。

    Returns:
        ApiResponse[MonitorGrafanaView]: 统一响应，data 为 Grafana 入口视图。
    """
    request.scope.setdefault("state", {})["audit_read"] = True  # type: ignore[index]
    return ApiResponse.ok(await MonitorGrafanaService(config_source).entry())


@router.get("/cache/stats", dependencies=[_REQUIRE_VIEW])
async def get_cache_stats(
    request: Request, config_source: ConfigSourceDep, metrics: MetricsDep
) -> ApiResponse[MonitorCacheStatsView]:
    """缓存统计（当前租户 + global 键分布、实例级内存 / 总键数、有效白名单 / 刷新域）。

    需要 `monitor:view` 权限；读取进操作日志。

    Args:
        request: 请求对象（声明读取审计）。
        config_source: 系统参数取数来源（租户值优先，缺失 / 非法回落 `[monitor]`）。

    Returns:
        ApiResponse[MonitorCacheStatsView]: 统一响应，data 为缓存统计视图。
    """
    request.scope.setdefault("state", {})["audit_read"] = True  # type: ignore[index]
    return ApiResponse.ok(await MonitorCacheService(config_source=config_source, metrics=metrics).stats())


@router.post("/cache/clean", dependencies=[_REQUIRE_CACHE])
async def clean_cache(
    req: MonitorCacheCleanRequest,
    config_source: ConfigSourceDep,
    metrics: MetricsDep,
) -> ApiResponse[MonitorCacheCleanView]:
    """按已登记缓存域前缀清理（形态 / 持久状态 / 白名单前置校验零删除）。

    需要 `monitor:cache` 权限；写方法由操作日志中间件自动留痕。

    Args:
        req: 清理请求（`prefix` 为已登记缓存域前缀名）。
        config_source: 系统参数取数来源（配置收窄白名单）。

    Returns:
        ApiResponse[MonitorCacheCleanView]: 统一响应，data 为清理结果。
    """
    return ApiResponse.ok(await MonitorCacheService(config_source=config_source, metrics=metrics).clean(req.prefix))


@router.post("/cache/refresh", dependencies=[_REQUIRE_CACHE])
async def refresh_cache(
    config_source: ConfigSourceDep,
    lock: LockDep,
    metrics: MetricsDep,
    req: MonitorCacheRefreshRequest | None = None,
) -> ApiResponse[MonitorCacheRefreshView]:
    """热数据刷新（逐域互斥锁防击穿 + 删值键 + 既有版本键递增）。

    需要 `monitor:cache` 权限；请求体可省略（按配置生效域全量刷新）或显式指定 `domains`。

    Args:
        config_source: 系统参数取数来源（配置收窄刷新域）。
        lock: 应用分布式锁（逐域互斥防击穿）。
        req: 刷新请求（可省略；`domains` 缺省 / 空表示全量）。

    Returns:
        ApiResponse[MonitorCacheRefreshView]: 统一响应，data 为逐域刷新结果。
    """
    domains = req.domains if req is not None else None
    return ApiResponse.ok(
        await MonitorCacheService(config_source=config_source, lock=lock, metrics=metrics).refresh(domains)
    )
