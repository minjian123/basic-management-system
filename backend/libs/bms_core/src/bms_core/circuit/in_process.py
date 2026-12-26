"""熔断能力域真实实现：进程内三态熔断器（插件名 `in_process`，缺省启用）。

- `CircuitBreakerPolicy`：单依赖熔断策略（毫秒口径：失败阈值 / 统计窗口 / 打开时长 / 半开上限 / 探测租约）。
- `CircuitBreakerOptions`：全局默认策略＋按依赖覆盖；`from_settings` 从 `[circuit_breaker]` 构造。
- `CircuitClock` / `SystemCircuitClock`：单调毫秒时钟（测试可注入假时钟）。
- `InProcessCircuitBreaker`：按依赖标识隔离的三态状态机，完整实现 `BaseCircuitBreaker` 契约；
  半开探测名额带租约超时（取消 / 挂死超时按失败重开，不永久卡半开）。
- `InProcessCircuitBreakerFactory`：显式工厂（注入配置策略与可选指标器）。

低基数观测：状态 gauge / 转换计数 / 拒绝计数经可选注入 `BaseMetrics` 记录；转换与指标异常日志
只写事件名、依赖标识、状态与异常类名，不打印 URL / 参数 / 凭据 / 异常消息原文。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol, cast

from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseDataContract, BaseFrameworkObject, BaseValueObject
from bms_core.core.plugin import resolve_plugin
from bms_core.metrics.base import BaseMetrics

__all__ = [
    "CircuitBreakerOptions",
    "CircuitBreakerPolicy",
    "CircuitClock",
    "InProcessCircuitBreaker",
    "InProcessCircuitBreakerFactory",
    "SystemCircuitClock",
]

IN_PROCESS_CIRCUIT_PLUGIN_NAME = "in_process"
"""熔断真实实现插件名（`[circuit_breaker].provider`）。"""

_LOGGER = get_logger("bms")


class CircuitClock(Protocol):
    """可注入单调时钟（毫秒）。"""

    def now_ms(self) -> int:
        """当前单调毫秒。

        Returns:
            int: 单调毫秒。
        """
        ...


class SystemCircuitClock(BaseFrameworkObject):
    """生产时钟：`time.monotonic()` 毫秒。"""

    def now_ms(self) -> int:
        """当前单调毫秒。

        Returns:
            int: 单调毫秒。
        """
        return int(time.monotonic() * 1000)


@dataclass(frozen=True)
class CircuitBreakerPolicy(BaseValueObject):
    """单依赖熔断策略（毫秒口径）。"""

    failure_threshold: int = 5
    """窗口内连续失败达到该次数即打开。"""

    failure_window_ms: int = 30_000
    """连续失败计数有效窗口（毫秒；距上次失败超窗重算）。"""

    open_ms: int = 30_000
    """打开态持续时长（毫秒；到期进入半开探测）。"""

    half_open_max_calls: int = 1
    """半开态最大在途探测名额。"""

    half_open_probe_timeout_ms: int = 30_000
    """半开探测租约超时（毫秒；超时未回报按失败重开）。"""


@dataclass(frozen=True)
class CircuitBreakerOptions(BaseValueObject):
    """熔断配置值对象：全局默认策略＋按依赖覆盖。"""

    default_policy: CircuitBreakerPolicy
    """全局默认策略。"""

    overrides: ConcurrentStableFrozenDict[str, CircuitBreakerPolicy] = field(
        default_factory=lambda: ConcurrentStableFrozenDict[str, CircuitBreakerPolicy]()
    )
    """按依赖标识覆盖的完整策略。"""

    def policy_for(self, dependency: str) -> CircuitBreakerPolicy:
        """取依赖生效策略。

        Args:
            dependency: 依赖标识。

        Returns:
            CircuitBreakerPolicy: 覆盖策略或默认策略。
        """
        override = self.overrides.get(dependency)
        return override if override is not None else self.default_policy

    @classmethod
    def from_settings(cls, settings: Settings) -> CircuitBreakerOptions:
        """从 `[circuit_breaker]` 配置构造（秒转毫秒）。

        Args:
            settings: 应用配置。

        Returns:
            CircuitBreakerOptions: 熔断选项。
        """
        section = settings.circuit_breaker
        default_policy = CircuitBreakerPolicy(
            failure_threshold=section.failure_threshold,
            failure_window_ms=section.failure_window_seconds * 1000,
            open_ms=section.open_seconds * 1000,
            half_open_max_calls=section.half_open_max_calls,
            half_open_probe_timeout_ms=section.half_open_probe_timeout_seconds * 1000,
        )
        overrides: ConcurrentStableDict[str, CircuitBreakerPolicy] = ConcurrentStableDict()
        for dependency, override in section.overrides.items():
            overrides.set(
                dependency,
                CircuitBreakerPolicy(
                    failure_threshold=(
                        override.failure_threshold
                        if override.failure_threshold is not None
                        else default_policy.failure_threshold
                    ),
                    failure_window_ms=(
                        override.failure_window_seconds * 1000
                        if override.failure_window_seconds is not None
                        else default_policy.failure_window_ms
                    ),
                    open_ms=(
                        override.open_seconds * 1000 if override.open_seconds is not None else default_policy.open_ms
                    ),
                    half_open_max_calls=(
                        override.half_open_max_calls
                        if override.half_open_max_calls is not None
                        else default_policy.half_open_max_calls
                    ),
                    half_open_probe_timeout_ms=(
                        override.half_open_probe_timeout_seconds * 1000
                        if override.half_open_probe_timeout_seconds is not None
                        else default_policy.half_open_probe_timeout_ms
                    ),
                ),
            )
        frozen_overrides = ConcurrentStableFrozenDict[str, CircuitBreakerPolicy](
            {dependency: policy for dependency, policy in overrides.items()}
        )
        return cls(default_policy=default_policy, overrides=frozen_overrides)


@dataclass
class _Entry(BaseDataContract):
    """单个依赖的熔断状态条目（进程内，不跨副本）。"""

    policy: CircuitBreakerPolicy
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    last_failure_ms: int = 0
    opened_at_ms: int = 0
    probe_deadlines: ConcurrentStableList[int] = field(default_factory=lambda: ConcurrentStableList[int]())


class InProcessCircuitBreaker(BaseCircuitBreaker):
    """进程内三态熔断器（按依赖标识隔离；阈值与窗口由策略注入）。"""

    plugin_name: str = IN_PROCESS_CIRCUIT_PLUGIN_NAME
    auto_register: bool = False
    """经显式工厂登记（需注入配置策略与指标器，不参与自动收集）。"""

    def __init__(
        self,
        *,
        options: CircuitBreakerOptions | None = None,
        policy: CircuitBreakerPolicy | None = None,
        clock: CircuitClock | None = None,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化。

        Args:
            options: 熔断选项（全局＋按依赖覆盖）；与 `policy` 同给时 `options` 优先。
            policy: 单策略（测试 / 直接构造用）；未给 `options` 时生效。
            clock: 单调毫秒时钟（缺省 `SystemCircuitClock`）。
            metrics: 指标器（可选；为空跳过指标，指标异常不阻断业务）。
        """
        default_policy = policy if policy is not None else CircuitBreakerPolicy()
        self._options = options if options is not None else CircuitBreakerOptions(default_policy=default_policy)
        self._clock: CircuitClock = clock if clock is not None else SystemCircuitClock()
        self._metrics = metrics
        self._entries: ConcurrentStableDict[str, _Entry] = ConcurrentStableDict()

    @property
    def options(self) -> CircuitBreakerOptions:
        """熔断选项（供测试 / 装配核对）。

        Returns:
            CircuitBreakerOptions: 当前选项。
        """
        return self._options

    @property
    def metrics(self) -> BaseMetrics | None:
        """注入的指标器（未注入为 None）。

        Returns:
            BaseMetrics | None: 指标器。
        """
        return self._metrics

    async def _entry(self, dependency: str) -> _Entry:
        """取（或建）依赖状态条目；首建时发布初始状态 gauge。

        Args:
            dependency: 依赖标识。

        Returns:
            _Entry: 状态条目。
        """
        existing = self._entries.get(dependency)
        if existing is not None:
            return existing
        entry = _Entry(policy=self._options.policy_for(dependency))
        self._entries.set(dependency, entry)
        await self._emit_state_gauge(dependency, CircuitState.CLOSED)
        return entry

    async def _advance(self, dependency: str, entry: _Entry, now_ms: int) -> None:
        """惰性推进状态：打开到期转半开；半开探测租约超时按失败重开。

        Args:
            dependency: 依赖标识（日志 / 指标用）。
            entry: 状态条目。
            now_ms: 当前单调毫秒。
        """
        if entry.state is CircuitState.OPEN and now_ms - entry.opened_at_ms >= entry.policy.open_ms:
            entry.state = CircuitState.HALF_OPEN
            entry.failures = 0
            entry.probe_deadlines.clear()
            await self._publish_transition(dependency, CircuitState.OPEN, CircuitState.HALF_OPEN)
            return
        if entry.state is CircuitState.HALF_OPEN and self._has_expired_probe(entry, now_ms):
            entry.state = CircuitState.OPEN
            entry.opened_at_ms = now_ms
            entry.probe_deadlines.clear()
            await self._publish_transition(dependency, CircuitState.HALF_OPEN, CircuitState.OPEN)

    def _has_expired_probe(self, entry: _Entry, now_ms: int) -> bool:
        """是否存在已过期的半开探测租约。

        Args:
            entry: 状态条目。
            now_ms: 当前单调毫秒。

        Returns:
            bool: 存在过期租约为 True。
        """
        return any(deadline <= now_ms for deadline in entry.probe_deadlines)

    async def _publish_transition(
        self,
        dependency: str,
        previous: CircuitState,
        target: CircuitState,
    ) -> None:
        """发布状态转换指标与分级日志。

        Args:
            dependency: 依赖标识。
            previous: 原状态。
            target: 目标状态。
        """
        if target is CircuitState.OPEN:
            _LOGGER.warning(
                "circuit_breaker_transition",
                dependency=dependency,
                from_state=previous.value,
                to_state=target.value,
            )
        else:
            _LOGGER.info(
                "circuit_breaker_transition",
                dependency=dependency,
                from_state=previous.value,
                to_state=target.value,
            )
        await self._emit_state_gauge(dependency, target)
        await self._safe_counter(
            dependency,
            "bms_circuit_breaker_transition_total",
            ConcurrentStableDict(
                {
                    "dependency": dependency,
                    "from": previous.value,
                    "to": target.value,
                }
            ),
        )

    async def _record_rejected(self, dependency: str, state: CircuitState) -> None:
        """记录拒绝调用指标（不逐请求打 warning 日志）。

        Args:
            dependency: 依赖标识。
            state: 拒绝发生时状态（`open` / `half_open`）。
        """
        await self._safe_counter(
            dependency,
            "bms_circuit_breaker_rejected_total",
            ConcurrentStableDict({"dependency": dependency, "state": state.value}),
        )

    async def _emit_state_gauge(self, dependency: str, target: CircuitState) -> None:
        """发布当前状态 gauge（当前态 1，其余态 0）。

        Args:
            dependency: 依赖标识。
            target: 当前状态。
        """
        if self._metrics is None:
            return
        for state in CircuitState:
            try:
                await self._metrics.gauge(
                    "bms_circuit_breaker_state",
                    value=1.0 if state is target else 0.0,
                    labels={"dependency": dependency, "state": state.value},
                )
            except Exception as exc:
                self._log_metric_error(dependency, exc)
                return

    async def _safe_counter(
        self,
        dependency: str,
        name: str,
        labels: ConcurrentStableDict[str, str],
    ) -> None:
        """安全记录计数器（指标异常吞掉并 warning，不阻断业务）。

        Args:
            dependency: 依赖标识。
            name: 指标名。
            labels: 标签集。
        """
        if self._metrics is None:
            return
        try:
            await self._metrics.counter(name, labels=labels)
        except Exception as exc:
            self._log_metric_error(dependency, exc)

    def _log_metric_error(self, dependency: str, exc: BaseException) -> None:
        """记录指标异常告警（只写依赖与异常类名，不递归记指标）。

        Args:
            dependency: 依赖标识。
            exc: 指标实现抛出的异常。
        """
        _LOGGER.warning(
            "circuit_metric_error",
            dependency=dependency,
            error_type=type(exc).__name__,
        )

    async def allow(self, dependency: str) -> bool:
        """是否放行本次调用（打开快速拒绝；半开按名额限流）。

        Args:
            dependency: 依赖标识。

        Returns:
            bool: 放行 True。
        """
        entry = await self._entry(dependency)
        now_ms = self._clock.now_ms()
        await self._advance(dependency, entry, now_ms)
        if entry.state is CircuitState.OPEN:
            await self._record_rejected(dependency, CircuitState.OPEN)
            return False
        if entry.state is CircuitState.HALF_OPEN:
            if len(entry.probe_deadlines) >= entry.policy.half_open_max_calls:
                await self._record_rejected(dependency, CircuitState.HALF_OPEN)
                return False
            entry.probe_deadlines.add(now_ms + entry.policy.half_open_probe_timeout_ms)
            return True
        return True

    async def record_success(self, dependency: str) -> None:
        """记录调用成功（清零失败计数；半开探测成功则闭合）。

        Args:
            dependency: 依赖标识。
        """
        entry = await self._entry(dependency)
        entry.failures = 0
        if entry.state is CircuitState.HALF_OPEN:
            entry.probe_deadlines.clear()
            entry.opened_at_ms = 0
            entry.state = CircuitState.CLOSED
            await self._publish_transition(dependency, CircuitState.HALF_OPEN, CircuitState.CLOSED)

    async def record_failure(self, dependency: str) -> None:
        """记录调用失败（达阈值打开；半开探测失败立即重开）。

        Args:
            dependency: 依赖标识。
        """
        entry = await self._entry(dependency)
        now_ms = self._clock.now_ms()
        policy = entry.policy
        if entry.state is CircuitState.HALF_OPEN:
            entry.probe_deadlines.clear()
            entry.opened_at_ms = now_ms
            entry.state = CircuitState.OPEN
            await self._publish_transition(dependency, CircuitState.HALF_OPEN, CircuitState.OPEN)
            return
        if entry.state is CircuitState.OPEN:
            entry.opened_at_ms = now_ms
            return
        if now_ms - entry.last_failure_ms >= policy.failure_window_ms:
            entry.failures = 0
        entry.last_failure_ms = now_ms
        entry.failures += 1
        if entry.failures >= policy.failure_threshold:
            entry.opened_at_ms = now_ms
            entry.probe_deadlines.clear()
            entry.state = CircuitState.OPEN
            await self._publish_transition(dependency, CircuitState.CLOSED, CircuitState.OPEN)

    async def state(self, dependency: str) -> CircuitState:
        """当前熔断状态（原子推进：打开到期转半开、探测租约超时重开）。

        Args:
            dependency: 依赖标识。

        Returns:
            CircuitState: 当前状态。
        """
        entry = await self._entry(dependency)
        await self._advance(dependency, entry, self._clock.now_ms())
        return entry.state


class InProcessCircuitBreakerFactory(BasePluginFactory[InProcessCircuitBreaker]):
    """进程内熔断器工厂（`circuit_breaker:in_process`，读 `[circuit_breaker]`）。"""

    plugin_key: str = "circuit_breaker"
    plugin_name: str = IN_PROCESS_CIRCUIT_PLUGIN_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（熔断阈值与覆盖、指标实现选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> InProcessCircuitBreaker:
        """构造熔断器实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            InProcessCircuitBreaker: 进程内三态熔断器。
        """
        _ = options
        breaker_options = CircuitBreakerOptions.from_settings(self._settings)
        metrics = cast(
            "BaseMetrics",
            resolve_plugin(
                "metrics",
                self._settings.metrics.provider,
                expected_version=BaseMetrics.contract_version,
            ),
        )
        return InProcessCircuitBreaker(options=breaker_options, metrics=metrics)
