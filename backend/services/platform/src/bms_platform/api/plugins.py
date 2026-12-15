"""跨服务插件聚合视图路由：经服务间公开契约汇总各启用平台服务的插件清单（只读、不含密钥）。

- 触发条件已满足（2026-12-15）：按服务差异化的插件配置已出现（`locale_registry` / `translator`），
  认证 / RBAC 阶段已收口；本路由由占位转为真实实现；
- 范围：应用级服务目录中 `service_key` 非空、状态启用、非产品分组的平台服务（按 `service_key` 升序，
  含 `platform` 自身）；自身本进程组装、不自调用，其余经 `service_client` 并发调用 `GET /api/v1/plugins`；
- 降级：单服务不可达 / 超时 / 非 2xx / 载荷非法 → 该条目 `status="unreachable"`、`groups=[]`，整请求仍 200；
  每次远端调用 `ServiceCallPolicy(timeout=5.0, max_retries=0)`（快速失败、不重试）；
- 鉴权：双模（登录用户须持 `platform:manage`、平台超管豁免；东西向服务身份放行）；本路由须先于
  `/plugins/{plugin_key}` 注册（应用工厂在服务路由之后挂载共享插件清单路由）。
"""

import asyncio
from collections.abc import Mapping
from typing import Annotated, Literal, cast

from fastapi import Depends, Request
from pydantic import ValidationError

from bms_core.api.base import AuthContext, BaseRouter, require_auth_or_service
from bms_core.api.plugins import PLUGINS_PATH, ensure_plugin_manage, plugin_groups
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError, RateLimitError, ServiceUnavailableError
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.plugin import (
    PluginAggregateResponse,
    PluginAggregateServiceResponse,
    PluginGroupResponse,
)
from bms_core.servicecall.base import (
    BaseServiceClient,
    ServiceCallPolicy,
    ServiceRequest,
    ServiceResponse,
    get_service_client,
)
from bms_core.services.module_registry import (
    ModuleRecord,
    ModuleRegistry,
    ModuleStatus,
    ServiceGroup,
)

router = BaseRouter(
    key="plugin_aggregate",
    prefix="/plugins",
    tags=["plugin"],
    dependencies=[Depends(require_auth_or_service)],
)

ContextDep = Annotated[AuthContext, Depends(require_auth_or_service)]
ClientDep = Annotated[BaseServiceClient, Depends(get_service_client)]

AGGREGATE_CALL_POLICY = ServiceCallPolicy(timeout=5.0, max_retries=0)
"""聚合远端取数策略：单服务超时 5 秒、不重试（运营视图快速失败，与配额投影同口径）。"""


def _target_records(request: Request) -> ConcurrentStableList[ModuleRecord]:
    """取待聚合服务记录（应用级服务目录中已启用、非产品分组的平台服务，按 `service_key` 升序）。

    Args:
        request: 请求对象（取应用级服务目录视图 `app.state.module_registry`）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 待聚合服务记录（升序）。
    """
    registry = cast("ModuleRegistry", request.app.state.module_registry)
    targets: ConcurrentStableList[ModuleRecord] = ConcurrentStableList()
    for record in registry.catalog_records():
        if (
            record.service_key is not None
            and record.status == ModuleStatus.ENABLED
            and record.service_group != ServiceGroup.PRODUCT
        ):
            targets.add(record)
    return ConcurrentStableList(sorted(targets, key=lambda record: cast("str", record.service_key)))


def _service_entry(
    record: ModuleRecord,
    *,
    status: Literal["ok", "unreachable"],
    groups: ConcurrentStableList[PluginGroupResponse],
) -> PluginAggregateServiceResponse:
    """组装单个服务聚合条目。

    Args:
        record: 服务目录记录（取 `service_key` / `name`）。
        status: 取数结果（`ok` / `unreachable`）。
        groups: 该服务插件清单分组（不可达时为空）。

    Returns:
        PluginAggregateServiceResponse: 服务聚合条目。
    """
    return PluginAggregateServiceResponse(
        service_key=cast("str", record.service_key),
        service_title=record.name,
        status=status,
        groups=groups,
    )


def _normalize_group(raw: object) -> object:
    """按已知字段规整远端分组条目（丢弃多余字段防密钥透传，字段缺失交模型校验拒绝）。

    Args:
        raw: 远端返回的单个分组条目（任意 JSON 值）。

    Returns:
        object: 只含清单契约字段的字典；非映射原样返回交模型校验拒绝。
    """
    if not isinstance(raw, Mapping):
        return raw
    group = cast("Mapping[str, object]", raw)
    raw_items = group.get("implementations")
    items: object = raw_items
    if isinstance(raw_items, list):
        normalized_items: ConcurrentStableList[object] = ConcurrentStableList()
        for raw_entry in cast("list[object]", raw_items):
            if isinstance(raw_entry, Mapping):
                entry = cast("Mapping[str, object]", raw_entry)
                normalized_items.add(
                    {
                        "plugin_name": entry.get("plugin_name"),
                        "contract_version": entry.get("contract_version"),
                        "status": entry.get("status"),
                    }
                )
            else:
                normalized_items.add(raw_entry)
        items = normalized_items.to_list()
    return {
        "plugin_key": group.get("plugin_key"),
        "provider": group.get("provider"),
        "implementations": items,
    }


def _parse_groups(response: ServiceResponse) -> ConcurrentStableList[PluginGroupResponse] | None:
    """解析对端 `GET /api/v1/plugins` 响应为插件分组清单（任意不合法返回 None 触发降级）。

    Args:
        response: 服务间调用响应。

    Returns:
        ConcurrentStableList[PluginGroupResponse] | None: 分组清单；非 2xx / 载荷非法返回 None。
    """
    if not 200 <= response.status_code < 300:
        return None
    payload = response.payload()
    if not isinstance(payload, Mapping):
        return None
    body = cast("Mapping[str, object]", payload)
    data = body.get("data")
    if body.get("code") != 0 or not isinstance(data, list):
        return None
    groups: ConcurrentStableList[PluginGroupResponse] = ConcurrentStableList()
    try:
        for item in cast("list[object]", data):
            groups.add(PluginGroupResponse.model_validate(_normalize_group(item)))
    except ValidationError:
        return None
    return groups


async def _fetch_groups(
    service_key: str, client: BaseServiceClient
) -> ConcurrentStableList[PluginGroupResponse] | None:
    """经服务间公开契约取单个服务的插件清单（不可达 / 载荷非法返回 None，不抛）。

    Args:
        service_key: 目标服务标识。
        client: 服务间调用客户端。

    Returns:
        ConcurrentStableList[PluginGroupResponse] | None: 插件分组；失败返回 None。
    """
    call = ServiceRequest(service=service_key, method="GET", path=PLUGINS_PATH, policy=AGGREGATE_CALL_POLICY)
    try:
        response = await client.call(call)
    except ParamError, RateLimitError, ServiceUnavailableError:
        return None
    return _parse_groups(response)


async def _aggregate_one(
    record: ModuleRecord, request: Request, client: BaseServiceClient
) -> PluginAggregateServiceResponse:
    """汇总单个服务条目（本服务本进程直取、不自调用；其余经服务间契约取数）。

    Args:
        record: 服务目录记录。
        request: 请求对象（取本服务插件清单）。
        client: 服务间调用客户端。

    Returns:
        PluginAggregateServiceResponse: 服务聚合条目。
    """
    service_key = cast("str", record.service_key)
    if service_key == cast("str", request.app.state.service_identity.name):
        return _service_entry(record, status="ok", groups=plugin_groups(request))
    groups = await _fetch_groups(service_key, client)
    if groups is None:
        return _service_entry(record, status="unreachable", groups=ConcurrentStableList())
    return _service_entry(record, status="ok", groups=groups)


@router.get("/aggregate")
async def aggregate_plugins(request: Request, context: ContextDep, client: ClientDep) -> ApiResponse:
    """跨服务插件聚合视图（真实实现，只读）。

    汇总全部已启用平台服务的插件清单供平台超管统一查看（需求 01-4）。本服务（platform）自身
    直接从本进程装配摘要组装，其余服务经服务间公开契约 `service_client` 并发调用各服务
    `GET /api/v1/plugins` 取数；单服务不可达 / 非 2xx / 载荷非法降级为 `status="unreachable"`、
    `groups=[]`，不使整请求失败。**注意**：本路由须先于 `/plugins/{plugin_key}` 注册。

    Args:
        request: 请求对象。
        context: 入站身份（服务身份或登录态）。
        client: 服务间调用客户端（经依赖注入获取）。

    Returns:
        ApiResponse: 统一响应，data 为 `{placeholder: false, services: [...]}`。

    Raises:
        PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
    """
    await ensure_plugin_manage(request, context)
    targets = _target_records(request)
    entries = await asyncio.gather(*(_aggregate_one(record, request, client) for record in targets))
    return ApiResponse.ok(PluginAggregateResponse(placeholder=False, services=ConcurrentStableList(entries)))
