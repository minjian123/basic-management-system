"""服务任务处理器注册表（03_06）：代码自持声明装载 + 进程内注册通道 + 只读目录。

- 装配期 `register(descriptor, handler)` 校验描述符 / 处理器键 / 能力声明 / 重复键（`CatalogError` 拒启）；
- 运行期只读：`get` / `get_handler` / `descriptors` / `registered_handler_keys`；
- 默认允许能力集合取 workflow 消费使用声明（`WORKFLOW_CAPABILITY_USAGES`）中 `degrade=none` 的能力名；
- 不访问数据库、不写表、不读取产品仓；后续可替换为数据库 / 注册表声明装载而不改消费方。
"""

from __future__ import annotations

import operator

from bms_core.collaboration.usage import DEGRADE_NONE
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.capabilities import WORKFLOW_CAPABILITY_USAGES
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ServiceTaskHandlerDescriptor,
    validate_handler_descriptor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import BaseServiceTaskHandler

__all__ = [
    "RegisteredServiceTaskHandler",
    "ServiceTaskHandlerRegistry",
    "default_allowed_capabilities",
]


def default_allowed_capabilities() -> ConcurrentStableFrozenSet[str]:
    """取默认允许能力集合（workflow 消费使用声明中 `degrade=none` 的能力名）。

    Returns:
        ConcurrentStableFrozenSet[str]: 允许能力名集合。
    """
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for usage in WORKFLOW_CAPABILITY_USAGES:
        if usage.degrade == DEGRADE_NONE:
            names.add(usage.name)
    return ConcurrentStableFrozenSet(names)


class RegisteredServiceTaskHandler(BaseFrameworkObject):
    """已登记处理器项（描述符 + 进程内实现）。"""

    def __init__(self, descriptor: ServiceTaskHandlerDescriptor, handler: BaseServiceTaskHandler) -> None:
        """初始化登记项。

        Args:
            descriptor: 处理器描述符。
            handler: 处理器实现。
        """
        self.descriptor = descriptor
        """处理器描述符（冻结值对象）。"""

        self.handler = handler
        """处理器实现（进程内处理器；`capability` 模式不使用实现体）。"""


class ServiceTaskHandlerRegistry(BaseFrameworkObject):
    """服务任务处理器注册表（装配期写入 / 运行期只读；重复键拒启）。"""

    def __init__(self, *, allowed_capabilities: ConcurrentStableFrozenSet[str] | None = None) -> None:
        """初始化注册表。

        Args:
            allowed_capabilities: 允许的能力名集合（缺省取 workflow 消费使用声明中 `degrade=none` 的能力名）。
        """
        self._allowed_capabilities = (
            allowed_capabilities if allowed_capabilities is not None else default_allowed_capabilities()
        )
        self._handlers: ConcurrentStableDict[str, RegisteredServiceTaskHandler] = ConcurrentStableDict()

    @property
    def allowed_capabilities(self) -> ConcurrentStableFrozenSet[str]:
        """允许的能力名集合（冻结）。

        Returns:
            ConcurrentStableFrozenSet[str]: 允许能力名集合。
        """
        return self._allowed_capabilities

    def register(self, descriptor: ServiceTaskHandlerDescriptor, handler: BaseServiceTaskHandler) -> None:
        """登记处理器（注册通道；描述符非法 / 处理器键不一致 / 重复键即拒）。

        Args:
            descriptor: 处理器描述符。
            handler: 处理器实现（`BaseServiceTaskHandler` 实例）。

        Raises:
            CatalogError: 描述符非法、处理器类型非法、处理器键与描述符不一致或键重复。
        """
        validate_handler_descriptor(descriptor, allowed_capabilities=self._allowed_capabilities)
        if not isinstance(handler, BaseServiceTaskHandler):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise CatalogError(f"服务任务处理器实现类型非法（{descriptor.handler_key}）：须继承 BaseServiceTaskHandler")
        if handler.handler_key != descriptor.handler_key:
            raise CatalogError(
                f"服务任务处理器键不一致：描述符 {descriptor.handler_key!r} ≠ 实现 {handler.handler_key!r}"
            )
        if descriptor.handler_key in self._handlers:
            raise CatalogError(f"服务任务处理器键重复登记：{descriptor.handler_key}")
        self._handlers.set(
            descriptor.handler_key,
            RegisteredServiceTaskHandler(descriptor=descriptor, handler=handler),
        )

    def get(self, handler_key: str) -> RegisteredServiceTaskHandler | None:
        """按处理器键取登记项（未登记返回 None）。

        Args:
            handler_key: 处理器键。

        Returns:
            RegisteredServiceTaskHandler | None: 登记项；未登记返回 None。
        """
        return self._handlers.get(handler_key)

    def get_handler(self, handler_key: str) -> ServiceTaskHandlerDescriptor | None:
        """按处理器键取描述符（目录协议消费；未登记返回 None）。

        Args:
            handler_key: 处理器键。

        Returns:
            ServiceTaskHandlerDescriptor | None: 描述符；未登记返回 None。
        """
        registered = self._handlers.get(handler_key)
        return registered.descriptor if registered is not None else None

    def descriptors(self) -> ConcurrentStableList[ServiceTaskHandlerDescriptor]:
        """取全部处理器描述符（按处理器键升序，返回新副本）。

        Returns:
            ConcurrentStableList[ServiceTaskHandlerDescriptor]: 描述符清单。
        """
        ordered: ConcurrentStableList[ServiceTaskHandlerDescriptor] = ConcurrentStableList()
        for _key, registered in sorted(self._handlers.to_list(), key=operator.itemgetter(0)):
            ordered.add(registered.descriptor)
        return ordered

    def registered_handler_keys(self) -> ConcurrentStableFrozenSet[str]:
        """取已登记处理器键集合（定义校验目录协议消费）。

        Returns:
            ConcurrentStableFrozenSet[str]: 已登记处理器键集合。
        """
        return ConcurrentStableFrozenSet(self._handlers.keys())
