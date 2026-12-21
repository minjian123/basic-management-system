"""服务任务处理器目录窄端口与默认空实现（02_02 决策 7 / 03_06 扩展）。

- `ServiceTaskHandlerCatalog`：定义校验所需的只读目录端口（返回已登记处理器键集合与描述符）；
- `EmptyServiceTaskHandlerCatalog`：默认空实现，不登记任何处理器（默认拒绝全部 serviceTask）；
- 真实目录由 `default_service_task_registry()` 替换注入校验器（装配期注入）；
- 本模块不承载登记元数据与执行调用（实现归 `services/service_task/`）。
"""

from __future__ import annotations

from typing import Protocol

from bms_core.core.concurrent import ConcurrentStableFrozenSet
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.service_task.descriptors import ServiceTaskHandlerDescriptor

__all__ = [
    "EmptyServiceTaskHandlerCatalog",
    "ServiceTaskHandlerCatalog",
]


class ServiceTaskHandlerCatalog(Protocol):
    """服务任务处理器目录协议（只读查询，不执行处理器）。"""

    def registered_handler_keys(self) -> ConcurrentStableFrozenSet[str]:
        """返回当前已登记的处理器键集合。

        Returns:
            ConcurrentStableFrozenSet[str]: 已登记处理器键集合。
        """
        ...

    def get_handler(self, handler_key: str) -> ServiceTaskHandlerDescriptor | None:
        """按处理器键取描述符（未登记返回 None）。

        Args:
            handler_key: 处理器键。

        Returns:
            ServiceTaskHandlerDescriptor | None: 描述符；未登记返回 None。
        """
        ...


class EmptyServiceTaskHandlerCatalog(BaseFrameworkObject):
    """默认空处理器目录：无任何已登记处理器键（fail-closed）。"""

    def registered_handler_keys(self) -> ConcurrentStableFrozenSet[str]:
        """返回空集合（任何服务任务均判未登记）。

        Returns:
            ConcurrentStableFrozenSet[str]: 空集合。
        """
        return ConcurrentStableFrozenSet()

    def get_handler(self, handler_key: str) -> ServiceTaskHandlerDescriptor | None:
        """未登记任何处理器，恒返回 None。

        Args:
            handler_key: 处理器键。

        Returns:
            ServiceTaskHandlerDescriptor | None: 恒为 None。
        """
        del handler_key
        return None
