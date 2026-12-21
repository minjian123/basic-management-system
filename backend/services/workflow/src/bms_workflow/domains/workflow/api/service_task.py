"""服务任务处理器清单接口（03_06）：`GET /api/v1/wf/service-task-handlers`。

- 登录态 + `wf:query`；返回 `{handlers, total}` 完整描述符（非分页全量，按处理器键升序）；
- 只读默认注册表（不查库、不写库、不发事件）；供建模器属性面板与定义校验消费；
- 统一响应 `ApiResponse[ServiceTaskHandlerListResult]`。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from bms_core.api.base import BaseRouter, require_auth
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_workflow.domains.workflow.schemas.service_task import (
    ServiceTaskFieldItem,
    ServiceTaskHandlerItem,
    ServiceTaskHandlerListResult,
)
from bms_workflow.domains.workflow.services.service_task.builtin import default_service_task_registry
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
)
from bms_workflow.domains.workflow.services.service_task.registry import ServiceTaskHandlerRegistry

__all__ = ["get_service_task_registry", "router"]

router = BaseRouter(
    key="wf_service_task",
    prefix="/wf",
    tags=["wf-service-task"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_QUERY = Depends(require_permission("wf:query"))


def get_service_task_registry() -> ServiceTaskHandlerRegistry:
    """取应用处理器注册表（依赖注入提供者；缺省默认只读目录）。

    Returns:
        ServiceTaskHandlerRegistry: 处理器注册表。
    """
    return default_service_task_registry()


RegistryDep = Annotated[ServiceTaskHandlerRegistry, Depends(get_service_task_registry)]


def _to_field_item(schema: ServiceTaskFieldSchema) -> ServiceTaskFieldItem:
    """字段契约值对象 → 接口响应模型。

    Args:
        schema: 字段契约。

    Returns:
        ServiceTaskFieldItem: 响应字段项。
    """
    return ServiceTaskFieldItem(
        name=schema.name,
        type=schema.type,
        required=schema.required,
        description=schema.description,
    )


def _to_item(descriptor: ServiceTaskHandlerDescriptor) -> ServiceTaskHandlerItem:
    """处理器描述符 → 接口响应模型。

    Args:
        descriptor: 处理器描述符。

    Returns:
        ServiceTaskHandlerItem: 响应处理器项。
    """
    input_fields: ConcurrentStableList[ServiceTaskFieldItem] = ConcurrentStableList()
    for field in descriptor.input_fields:
        input_fields.add(_to_field_item(field))
    output_fields: ConcurrentStableList[ServiceTaskFieldItem] = ConcurrentStableList()
    for field in descriptor.output_fields:
        output_fields.add(_to_field_item(field))
    sensitive: ConcurrentStableList[str] = ConcurrentStableList()
    for name in descriptor.sensitive_input_fields:
        sensitive.add(name)
    return ServiceTaskHandlerItem(
        handler_key=descriptor.handler_key,
        name=descriptor.name,
        description=descriptor.description,
        implementation=descriptor.implementation,
        capability_name=descriptor.capability_name,
        input_fields=input_fields,
        output_fields=output_fields,
        timeout_seconds=descriptor.timeout_seconds,
        error_policy=descriptor.error_policy,
        max_retries=descriptor.max_retries,
        retry_backoff_seconds=descriptor.retry_backoff_seconds,
        rate_limit_per_minute=descriptor.rate_limit_per_minute,
        required_permission=descriptor.required_permission,
        sensitive_input_fields=sensitive,
    )


@router.get("/service-task-handlers", dependencies=[_REQUIRE_QUERY])
async def list_service_task_handlers(
    registry: RegistryDep,
) -> ApiResponse[ServiceTaskHandlerListResult]:
    """查询服务任务处理器清单（供建模器属性面板与校验消费）。

    Args:
        registry: 处理器注册表（默认只读目录 / 测试可注入覆盖）。

    Returns:
        ApiResponse[ServiceTaskHandlerListResult]: 处理器完整描述符清单与总数。
    """
    handlers: ConcurrentStableList[ServiceTaskHandlerItem] = ConcurrentStableList()
    for descriptor in registry.descriptors():
        handlers.add(_to_item(descriptor))
    return ApiResponse.ok(ServiceTaskHandlerListResult(handlers=handlers, total=len(handlers)))
