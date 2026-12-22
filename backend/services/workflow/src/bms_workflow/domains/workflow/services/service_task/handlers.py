"""服务任务处理器执行契约（03_06）：调用参数、执行上下文、失败分类与处理器基类。

- `ServiceTaskInvocation`：值对象（执行期描述符复检 + 入参解析 + 幂等键后的调用参数）；
- `ServiceTaskHandlerContext`：框架对象（进程内处理器嵌套能力调用的受控入口，仅允许描述符声明能力）；
- `ServiceTaskExecutionFailure`：执行期失败分类（`reason` 为五个 `service_task_*` 之一，携带可重试标记）；
- `BaseServiceTaskHandler`：进程内处理器抽象基类（继承统一框架对象体系）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenSet,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject

__all__ = [
    "BaseServiceTaskHandler",
    "CapabilityInvoker",
    "ServiceTaskExecutionFailure",
    "ServiceTaskHandlerContext",
    "ServiceTaskInvocation",
]

CapabilityInvoker = Callable[
    [str, ConcurrentStableFrozenDict[str, object]], Awaitable[ConcurrentStableDict[str, object]]
]
"""嵌套能力调用器签名：`(能力名, JSON 体映射) -> 统一响应 data 映射`。"""


def _empty_inputs() -> ConcurrentStableDict[str, object]:
    """构造空入参映射默认值（dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableDict[str, object]: 空映射。
    """
    return ConcurrentStableDict()


class ServiceTaskExecutionFailure(Exception, BaseFrameworkObject):
    """服务任务执行期失败（供执行器统一重试 / 映射 reason）。"""

    def __init__(self, reason: str, detail: str, *, retryable: bool) -> None:
        """初始化执行失败。

        Args:
            reason: 失败原因（`service_task_*` 五类之一）。
            detail: 中文失败描述（截断 ≤256，不含输入 / 输出原文）。
            retryable: 是否允许按处理器策略重试。
        """
        super().__init__(detail[:256])
        self.reason = reason
        """失败原因分类。"""

        self.detail = detail[:256]
        """失败描述（已截断）。"""

        self.retryable = retryable
        """是否可重试。"""


@dataclass(frozen=True)
class ServiceTaskInvocation(BaseValueObject):
    """服务任务处理器单次调用参数（已通过描述符复检与入参解析）。"""

    handler_key: str
    """处理器键。"""

    instance_id: str
    """流程实例主键（字符串；缺失空串）。"""

    node_id: str
    """BPMN 服务任务节点标识。"""

    invocation_key: str
    """确定性调用幂等键（`wf-svc:{instance_id}:{node_id}:{occurrence}`）。"""

    inputs: ConcurrentStableDict[str, object] = field(default_factory=_empty_inputs)
    """已解析后的处理器入参（映射键 → JSON 值）。"""

    attempt: int = 1
    """当前尝试序号（1 起）。"""


class ServiceTaskHandlerContext(BaseFrameworkObject):
    """服务任务处理器执行上下文（进程内处理器嵌套能力调用的唯一入口）。"""

    def __init__(
        self,
        *,
        invoke_capability: CapabilityInvoker,
        capability_name: str | None,
        allowed_capabilities: ConcurrentStableFrozenSet[str],
    ) -> None:
        """初始化执行上下文。

        Args:
            invoke_capability: 能力调用回调（由执行器注入，复用统一鉴权 / 策略 / 幂等头）。
            capability_name: 描述符声明的关联能力名（可为空）。
            allowed_capabilities: workflow 允许的能力名集合（消费使用声明 `degrade=none`）。
        """
        self._invoke_capability = invoke_capability
        self._capability_name = capability_name
        self._allowed_capabilities = allowed_capabilities

    async def call_capability(
        self,
        capability_name: str,
        *,
        payload: ConcurrentStableFrozenDict[str, object],
    ) -> ConcurrentStableDict[str, object]:
        """调用描述符声明的已登记能力（未声明 / 未授权立即失败，不发起调用）。

        Args:
            capability_name: 能力名（须与描述符 `capability_name` 一致且在工作流使用声明中）。
            payload: JSON 请求体（冻结并发映射）。

        Returns:
            ConcurrentStableDict[str, object]: 能力统一响应 `data` 映射。

        Raises:
            ServiceTaskExecutionFailure: 能力名未声明 / 未授权（不可重试）。
        """
        declared = self._capability_name
        if (
            not capability_name
            or declared is None
            or capability_name != declared
            or capability_name not in self._allowed_capabilities
        ):
            raise ServiceTaskExecutionFailure(
                "service_task_failed",
                f"服务任务处理器能力调用未声明或未授权：{capability_name}",
                retryable=False,
            )
        return await self._invoke_capability(capability_name, payload)


class BaseServiceTaskHandler(BaseFrameworkObject, ABC):
    """进程内服务任务处理器基类（注册表校验 `handler_key` 与描述符一致）。"""

    handler_key: str = ""
    """处理器键（子类必须与登记描述符的 `handler_key` 一致）。"""

    @abstractmethod
    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        """执行处理器并返回出参对象映射。

        Args:
            invocation: 已复检 / 解析后的调用参数。
            context: 执行上下文（能力调用入口）。

        Returns:
            ConcurrentStableDict[str, object]: 出参映射（键须命中描述符 `output_fields`）。

        Raises:
            ServiceTaskExecutionFailure: 处理器显式失败（按 reason / retryable 分类）。
        """
        ...
