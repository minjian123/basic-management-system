"""系统监控管理面端点：`/api/v1/monitor`（依赖状态 / Grafana 入口）。

- **鉴权**：模块级 `require_auth` + 端点级 `monitor:view`（权限码来自 01_02 既有平台种子）；
- **审计**：两端点声明 `audit_read`，读取进操作日志（读方法按端点显式另记）；
- **只读**：不落库、不缓存、不改业务状态；依赖状态复用健康检查注册表，Grafana 配置经 `MonitorConfig.load`。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from bms_core.api.base import BaseRouter, require_auth
from bms_core.api.deps import get_config_source, get_health_check_registry
from bms_core.config.base import BaseConfigSource
from bms_core.health.base import BaseHealthCheckRegistry
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_platform.domains.monitor.schemas.monitor import MonitorDependenciesView, MonitorGrafanaView
from bms_platform.domains.monitor.services.monitor import MonitorDependencyService, MonitorGrafanaService

__all__ = ["router"]

router = BaseRouter(
    key="monitor",
    prefix="/monitor",
    tags=["monitor"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_VIEW = Depends(require_permission("monitor:view"))

RegistryDep = Annotated[BaseHealthCheckRegistry, Depends(get_health_check_registry)]
ConfigSourceDep = Annotated[BaseConfigSource, Depends(get_config_source)]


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
