"""消息平台 RPC 熔断适配（04-4）：复用 `bms_core.circuit.in_process` 三态核心实现。

**统一实现来源**：三态状态机与阈值语义已上移 `bms_core/circuit/in_process.py`（14_02_01）；
本模块只保留消息协议侧的 `service:<key>` 依赖标识与既有 `CircuitPolicy`（毫秒字段）/ `Clock`
口径换算，避免两套算法漂移；既有导出名与行为保持不变。

**手动实例化、不经插件注册表**：`RpcClient` 构造注入熔断器；服务化装配由
`assembly.MsgServiceClientFactory` 解析 `[circuit_breaker]` 配置并以 `PolicyCircuitBreaker` 包装注入。
"""

from __future__ import annotations

from bms_core.circuit.in_process import CircuitBreakerPolicy
from bms_core.circuit.in_process import (
    InProcessCircuitBreaker as _CoreInProcessCircuitBreaker,
)
from bms_core.msgclient.retry import CircuitPolicy, Clock
from bms_core.servicecall.base import service_dependency

__all__ = ["InProcessCircuitBreaker", "rpc_dependency"]


def rpc_dependency(service: str) -> str:
    """RPC 调用的熔断依赖标识（与 bms 服务间调用同一命名空间）。

    Args:
        service: 目标服务标识。

    Returns:
        str: `service:<service>`。
    """
    return service_dependency(service)


class InProcessCircuitBreaker(_CoreInProcessCircuitBreaker):
    """消息 RPC 进程内熔断器（毫秒口径 `CircuitPolicy` 换算到统一核心策略）。"""

    plugin_name = ""
    """协议内手动实例化，不作为 `[circuit_breaker]` 插件候选登记。"""

    def __init__(self, *, policy: CircuitPolicy | None = None, clock: Clock | None = None) -> None:
        """初始化。

        Args:
            policy: 消息协议熔断参数（毫秒口径；缺省取 `CircuitPolicy()` 的仓内常量默认值）。
            clock: 单调时钟（缺省核心系统时钟；接受 `msgclient.retry.Clock`）。
        """
        active = policy if policy is not None else CircuitPolicy()
        core_policy = CircuitBreakerPolicy(
            failure_threshold=active.failure_threshold,
            failure_window_ms=active.window_ms,
            open_ms=active.open_ms,
            half_open_max_calls=active.half_open_max_calls,
            half_open_probe_timeout_ms=CircuitBreakerPolicy().half_open_probe_timeout_ms,
        )
        super().__init__(policy=core_policy, clock=clock)
