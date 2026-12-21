"""平台内建服务任务处理器声明与默认只读目录（03_06）。

内建处理器（平台代码自持声明，单一事实源）：
- `platform.echo`：进程内回显样例（入参 `value: any` 可选，出参 `echo: any` 必填）；
- `platform.user.lookup`：进程内适配处理器，经能力 `platform.user.query` 查询平台用户
  （入参 `user_id: number` 必填；出参 `found: boolean` 必填 / `name: string` 可选 / `status: string` 可选）。

默认注册表进程内单例只读；测试 / 后续接入可构造独立 `ServiceTaskHandlerRegistry` 注册扩展。
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_workflow.capabilities import CAPABILITY_PLATFORM_USER_QUERY
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ERROR_POLICY_FAIL,
    IMPLEMENTATION_IN_PROCESS,
    REASON_FAILED,
    REASON_INPUT_INVALID,
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import (
    BaseServiceTaskHandler,
    ServiceTaskExecutionFailure,
    ServiceTaskHandlerContext,
    ServiceTaskInvocation,
)
from bms_workflow.domains.workflow.services.service_task.registry import ServiceTaskHandlerRegistry

__all__ = [
    "PLATFORM_ECHO_HANDLER_KEY",
    "PLATFORM_USER_LOOKUP_HANDLER_KEY",
    "PlatformEchoHandler",
    "PlatformUserLookupHandler",
    "builtin_declarations",
    "default_service_task_registry",
]

PLATFORM_ECHO_HANDLER_KEY = "platform.echo"
"""平台内建回显处理器键（进程内端到端样例）。"""

PLATFORM_USER_LOOKUP_HANDLER_KEY = "platform.user.lookup"
"""平台内建用户查询处理器键（经能力 `platform.user.query` 查询）。"""

_DEFAULT_LOCK = threading.Lock()
"""默认注册表懒建锁。"""

_default_registry: ServiceTaskHandlerRegistry | None = None
"""默认只读注册表单例（首次调用构建）。"""


def _field(name: str, value_type: str, *, required: bool, description: str) -> ServiceTaskFieldSchema:
    """构造字段契约项的薄包装。

    Args:
        name: 字段名。
        value_type: 字段类型。
        required: 是否必填。
        description: 字段说明。

    Returns:
        ServiceTaskFieldSchema: 字段契约项。
    """
    return ServiceTaskFieldSchema(name=name, type=value_type, required=required, description=description)


class PlatformEchoHandler(BaseServiceTaskHandler):
    """平台内建回显处理器：将入参 `value` 原样回显到出参 `echo`。"""

    handler_key: str = PLATFORM_ECHO_HANDLER_KEY

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        """执行回显。

        Args:
            invocation: 调用参数（入参已解析）。
            context: 执行上下文（回显不使用）。

        Returns:
            ConcurrentStableDict[str, object]: `{"echo": value}`（value 未提供时为 None）。
        """
        del context
        result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        result.set("echo", invocation.inputs.get("value"))
        return result


class PlatformUserLookupHandler(BaseServiceTaskHandler):
    """平台内建用户查询处理器：经能力 `platform.user.query` 按用户主键查询。"""

    handler_key: str = PLATFORM_USER_LOOKUP_HANDLER_KEY

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        """执行用户查询并映射为 `found / name / status`。

        Args:
            invocation: 调用参数（入参 `user_id` 已通过数值类型复检）。
            context: 执行上下文（能力调用入口）。

        Returns:
            ConcurrentStableDict[str, object]: 命中 `{"found": True, "name": ..., "status": ...}`；
            未命中 `{"found": False}`。

        Raises:
            ServiceTaskExecutionFailure: 入参非正整数或能力响应结构非法。
        """
        raw_user_id = invocation.inputs.get("user_id")
        if isinstance(raw_user_id, bool) or not isinstance(raw_user_id, (int, float)):
            raise ServiceTaskExecutionFailure(REASON_INPUT_INVALID, "user_id 须为整数", retryable=False)
        if isinstance(raw_user_id, float) and not raw_user_id.is_integer():
            raise ServiceTaskExecutionFailure(REASON_INPUT_INVALID, "user_id 须为整数", retryable=False)
        user_id = int(raw_user_id)
        if user_id <= 0:
            raise ServiceTaskExecutionFailure(REASON_INPUT_INVALID, "user_id 须为正整数", retryable=False)
        ids: ConcurrentStableFrozenList[object] = ConcurrentStableFrozenList((user_id,))
        payload: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(
            {
                "ids": ids,
                "page": 1,
                "size": 1,
            }
        )
        data = await context.call_capability(CAPABILITY_PLATFORM_USER_QUERY, payload=payload)
        raw_list = data.get("list")
        if not isinstance(raw_list, (list, tuple)):
            raise ServiceTaskExecutionFailure(REASON_FAILED, "平台用户查询响应缺少 list 数组", retryable=False)
        rows = cast("list[object] | tuple[object, ...]", raw_list)
        if len(rows) == 0:
            missing: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            missing.set("found", False)
            return missing
        first: object = rows[0]
        if not isinstance(first, Mapping):
            raise ServiceTaskExecutionFailure(REASON_FAILED, "平台用户查询响应行类型非法", retryable=False)
        row = cast("Mapping[str, object]", first)
        name = row.get("name")
        status = row.get("status")
        if not isinstance(name, str) or not isinstance(status, str):
            raise ServiceTaskExecutionFailure(REASON_FAILED, "平台用户查询响应行字段类型非法", retryable=False)
        found: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        found.set("found", True)
        found.set("name", name)
        found.set("status", status)
        return found


def _echo_descriptor() -> ServiceTaskHandlerDescriptor:
    """构造 `platform.echo` 描述符。

    Returns:
        ServiceTaskHandlerDescriptor: 回显处理器描述符。
    """
    return ServiceTaskHandlerDescriptor(
        handler_key=PLATFORM_ECHO_HANDLER_KEY,
        name="回显处理器",
        description="将入参 value 原样回显到出参 echo（端到端样例）",
        implementation=IMPLEMENTATION_IN_PROCESS,
        capability_name=None,
        input_fields=ConcurrentStableFrozenList((_field("value", "any", required=False, description="回显值"),)),
        output_fields=ConcurrentStableFrozenList((_field("echo", "any", required=True, description="回显结果"),)),
        timeout_seconds=5.0,
        error_policy=ERROR_POLICY_FAIL,
        max_retries=0,
        retry_backoff_seconds=0.0,
        rate_limit_per_minute=0,
        required_permission=None,
    )


def _user_lookup_descriptor() -> ServiceTaskHandlerDescriptor:
    """构造 `platform.user.lookup` 描述符。

    Returns:
        ServiceTaskHandlerDescriptor: 用户查询处理器描述符。
    """
    return ServiceTaskHandlerDescriptor(
        handler_key=PLATFORM_USER_LOOKUP_HANDLER_KEY,
        name="平台用户查询处理器",
        description="经能力 platform.user.query 按用户主键查询平台用户存在与展示名 / 状态",
        implementation=IMPLEMENTATION_IN_PROCESS,
        capability_name=CAPABILITY_PLATFORM_USER_QUERY,
        input_fields=ConcurrentStableFrozenList(
            (_field("user_id", "number", required=True, description="平台用户主键"),)
        ),
        output_fields=ConcurrentStableFrozenList(
            (
                _field("found", "boolean", required=True, description="是否命中启用的平台用户"),
                _field("name", "string", required=False, description="用户展示名"),
                _field("status", "string", required=False, description="用户状态"),
            )
        ),
        timeout_seconds=5.0,
        error_policy=ERROR_POLICY_FAIL,
        max_retries=0,
        retry_backoff_seconds=0.0,
        rate_limit_per_minute=0,
        required_permission=None,
    )


def builtin_declarations() -> ConcurrentStableList[tuple[ServiceTaskHandlerDescriptor, BaseServiceTaskHandler]]:
    """返回平台内建处理器声明（描述符 + 实现，按登记序）。

    Returns:
        ConcurrentStableList[tuple[ServiceTaskHandlerDescriptor, BaseServiceTaskHandler]]: 声明列表。
    """
    declarations: ConcurrentStableList[tuple[ServiceTaskHandlerDescriptor, BaseServiceTaskHandler]] = (
        ConcurrentStableList()
    )
    declarations.add((_echo_descriptor(), PlatformEchoHandler()))
    declarations.add((_user_lookup_descriptor(), PlatformUserLookupHandler()))
    return declarations


def default_service_task_registry() -> ServiceTaskHandlerRegistry:
    """取默认只读处理器注册表（进程内单例；首次调用装载内建声明）。

    Returns:
        ServiceTaskHandlerRegistry: 默认注册表。

    Raises:
        CatalogError: 内建声明非法（编程错误 / 装配期拒启）。
    """
    global _default_registry
    with _DEFAULT_LOCK:
        if _default_registry is None:
            registry = ServiceTaskHandlerRegistry()
            for descriptor, handler in builtin_declarations():
                registry.register(descriptor, handler)
            _default_registry = registry
        return _default_registry
