"""共享插件清单只读路由：所有服务自动具备能力清单与单能力明细（只读、不含密钥）。

- 挂载：`BaseServiceApplicationFactory.create` 在服务自有路由之后统一挂载本路由（`/api/v1/plugins`），
  使服务自有静态子路径（如 platform 的 `/plugins/aggregate`）先于 `/plugins/{plugin_key}` 匹配；
- 鉴权：双模 `require_auth_or_service`——登录态用户须持 `platform:manage` 权限码（平台超管 / 系统管理员
  按 RBAC 豁免层级放行）；东西向纯服务身份放行（供跨服务插件聚合经公开契约取数）；无凭证 401；
- 数据源：装配摘要 `app.state.plugin_providers`（当前 provider 名，不含 `options` 密钥）+
  `plugin_registry_snapshot()`（已注册实现元信息）；请求期不实例化实现、不读配置。
"""

from typing import Annotated, cast

from fastapi import Depends, Path, Request

from bms_core.api.base import AuthContext, BaseRouter, require_auth_or_service
from bms_core.core.assembly import PLUGIN_WIRINGS
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import NotFoundError
from bms_core.core.plugin import NULL_PLUGIN_NAME, PluginImpl, plugin_registry_snapshot
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.plugin import PluginGroupResponse, PluginImplementationResponse

__all__ = [
    "PLUGINS_PATH",
    "PLUGIN_MANAGE_PERMISSION",
    "ensure_plugin_manage",
    "plugin_groups",
    "router",
]

PLUGIN_MANAGE_PERMISSION = "platform:manage"
"""插件清单只读接口权限码（平台超管接口；不落权限码种子，由运营授予、平台超管豁免）。"""

PLUGINS_PATH = "/api/v1/plugins"
"""各服务插件清单公开路径（跨服务聚合按此经 `service_client` 取数）。"""

_PORT_VERSIONS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {wiring.plugin_key: wiring.port.contract_version for wiring in PLUGIN_WIRINGS}
)
"""登记能力 → 端口契约版本（工厂实现报端口版本）。"""

router = BaseRouter(
    key="plugins",
    prefix="/plugins",
    tags=["plugin"],
    dependencies=[Depends(require_auth_or_service)],
)

ContextDep = Annotated[AuthContext, Depends(require_auth_or_service)]


async def ensure_plugin_manage(request: Request, context: AuthContext) -> None:
    """校验插件清单权限：服务身份放行；登录态须持 `platform:manage`。

    Args:
        request: 请求对象（登录态分支的权限码校验用）。
        context: 入站身份（服务身份或登录态）。

    Raises:
        PermissionError: 登录态缺少权限码（30001 / 403）。
    """
    if context.source != "service":
        await require_permission(PLUGIN_MANAGE_PERMISSION)(request)


def _group(
    plugin_key: str, provider: str, implementations: ConcurrentStableDict[str, PluginImpl]
) -> PluginGroupResponse:
    """组装单个能力分组（实现按 `plugin_name` 升序；不含密钥）。

    Args:
        plugin_key: 能力域键。
        provider: 当前选中的实现名。
        implementations: 已注册实现（`plugin_name → 实现`）。

    Returns:
        PluginGroupResponse: 分组响应。
    """
    port_version = _PORT_VERSIONS[plugin_key]
    items: ConcurrentStableList[PluginImplementationResponse] = ConcurrentStableList()
    for name in sorted(implementations):
        impl = implementations[name]
        version = getattr(impl, "contract_version", None) if isinstance(impl, type) else None
        items.add(
            PluginImplementationResponse(
                plugin_name=name,
                contract_version=version if isinstance(version, str) else port_version,
                status="active" if name == provider else "registered",
            )
        )
    return PluginGroupResponse(plugin_key=plugin_key, provider=provider, implementations=items)


def plugin_groups(request: Request) -> ConcurrentStableList[PluginGroupResponse]:
    """组装本应用插件清单分组（按 `plugin_key` 升序；不含 `options` 密钥）。

    Args:
        request: 请求对象（取应用装配摘要 `app.state.plugin_providers`）。

    Returns:
        ConcurrentStableList[PluginGroupResponse]: 能力分组清单。
    """
    providers = cast("ConcurrentStableDict[str, str]", request.app.state.plugin_providers)
    snapshot = plugin_registry_snapshot()
    groups: ConcurrentStableList[PluginGroupResponse] = ConcurrentStableList()
    for plugin_key in sorted(_PORT_VERSIONS):
        if plugin_key in snapshot:
            groups.add(_group(plugin_key, providers.get(plugin_key, NULL_PLUGIN_NAME), snapshot[plugin_key]))
    return groups


@router.get("")
async def list_plugins(request: Request, context: ContextDep) -> ApiResponse:
    """插件清单（按能力分组，只读）。

    Args:
        request: 请求对象。
        context: 入站身份（服务身份或登录态）。

    Returns:
        ApiResponse: 统一响应，data 为能力分组数组（`plugin_key` 升序）。

    Raises:
        PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
    """
    await ensure_plugin_manage(request, context)
    return ApiResponse.ok(plugin_groups(request).to_list())


@router.get("/{plugin_key}")
async def get_plugin(
    request: Request,
    context: ContextDep,
    plugin_key: Annotated[str, Path(description="能力域键（如 object_storage）")],
) -> ApiResponse:
    """单能力插件明细（只读）。

    Args:
        request: 请求对象。
        context: 入站身份（服务身份或登录态）。
        plugin_key: 能力域键。

    Returns:
        ApiResponse: 统一响应，data 为单能力分组。

    Raises:
        PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
        NotFoundError: 未登记能力（10002 / 404，全局处理器统一转响应）。
    """
    await ensure_plugin_manage(request, context)
    snapshot = plugin_registry_snapshot()
    if plugin_key not in _PORT_VERSIONS or plugin_key not in snapshot:
        raise NotFoundError(f"插件能力不存在：{plugin_key}")
    providers = cast("ConcurrentStableDict[str, str]", request.app.state.plugin_providers)
    return ApiResponse.ok(_group(plugin_key, providers.get(plugin_key, NULL_PLUGIN_NAME), snapshot[plugin_key]))
