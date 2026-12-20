"""服务任务处理器目录窄端口与默认空实现（02_02 决策 7）。

- `ServiceTaskHandlerCatalog`：定义校验所需的只读目录端口（返回已登记处理器键集合）；
- `EmptyServiceTaskHandlerCatalog`：默认实现，不登记任何处理器（未到 03_06 前所有 serviceTask 均被拒绝）；
- 03_06 实现真实登记 / 清单后替换注入，本模块不承载登记元数据与执行调用。
"""

from __future__ import annotations

from typing import Protocol

from bms_core.core.concurrent import ConcurrentStableFrozenSet
from bms_core.core.roots import BaseFrameworkObject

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


class EmptyServiceTaskHandlerCatalog(BaseFrameworkObject):
    """默认空处理器目录：无任何已登记处理器键（fail-closed）。"""

    def registered_handler_keys(self) -> ConcurrentStableFrozenSet[str]:
        """返回空集合（任何服务任务均判未登记）。

        Returns:
            ConcurrentStableFrozenSet[str]: 空集合。
        """
        return ConcurrentStableFrozenSet()
