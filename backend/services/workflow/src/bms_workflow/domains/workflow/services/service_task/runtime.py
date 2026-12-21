"""服务任务执行上下文（03_06）：引擎线程 → 执行器桥接的上下文变量。

- `ServiceTaskRuntimeContext`：值对象（执行器 + 主事件循环 + 实例上下文）；
- `current_service_task_context()`：引擎步内读取当前上下文（缺失即执行期复检失败）；
- `using_service_task_context(...)`：引擎服务在专用线程池工作单元内绑定 / 恢复上下文。

本模块不导入执行器（避免 `engine_service → service_task.executor → engine_service` 导入环）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bms_core.core.objects import BaseValueObject

if TYPE_CHECKING:
    from bms_workflow.domains.workflow.services.service_task.executor import ServiceTaskExecutor

__all__ = [
    "ServiceTaskRuntimeContext",
    "current_service_task_context",
    "using_service_task_context",
]


@dataclass(frozen=True)
class ServiceTaskRuntimeContext(BaseValueObject):
    """服务任务执行期运行时上下文（单次线程池工作单元内绑定）。"""

    executor: ServiceTaskExecutor
    """服务任务执行器。"""

    event_loop: asyncio.AbstractEventLoop
    """主事件循环（用于桥接执行器异步调用 / 能力调用）。"""

    instance_id: str
    """流程实例主键字符串（日志 / 幂等键 / 缺失兜底）。"""

    tenant_id: str | None = None
    """调用方租户主键字符串（能力调用随服务 JWT 透传；可空）。"""


_CONTEXT: ContextVar[ServiceTaskRuntimeContext | None] = ContextVar("service_task_runtime_context", default=None)
"""当前执行线程的服务任务运行时上下文（未绑定为 None）。"""


def current_service_task_context() -> ServiceTaskRuntimeContext | None:
    """读取当前服务任务运行时上下文。

    Returns:
        ServiceTaskRuntimeContext | None: 已绑定上下文；未绑定返回 None。
    """
    return _CONTEXT.get()


@contextmanager
def using_service_task_context(
    *,
    executor: ServiceTaskExecutor,
    event_loop: asyncio.AbstractEventLoop,
    instance_id: str,
    tenant_id: str | None = None,
) -> Generator[None]:
    """绑定服务任务运行时上下文（离开恢复原值，支持嵌套 / 并发线程隔离）。

    Args:
        executor: 服务任务执行器。
        event_loop: 主事件循环。
        instance_id: 流程实例主键字符串。
        tenant_id: 调用方租户主键字符串（可空）。

    Yields:
        None: 作用域内引擎步可执行服务任务。
    """
    context = ServiceTaskRuntimeContext(
        executor=executor,
        event_loop=event_loop,
        instance_id=instance_id,
        tenant_id=tenant_id,
    )
    token = _CONTEXT.set(context)
    try:
        yield
    finally:
        _CONTEXT.reset(token)
