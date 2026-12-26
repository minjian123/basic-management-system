"""降级能力域真实实现：配置化降级矩阵（插件名 `matrix`，缺省启用）。

- `FallbackRule`：单依赖规则（默认动作＋按异常类名动作覆盖）。
- `FallbackMatrixOptions`：默认动作、规则表与受保护依赖；`from_settings` 从 `[fallback]` 构造；
  构造期校验受保护依赖不得配置非 `raise` 动作（写 / 敏感动作 fail-closed）。
- `MatrixFallbackPolicy`：按依赖标识与异常类名（沿 MRO 从具体到父类）返回 `FallbackAction`；
  基座只返回动作、不接管调用链；内置默认矩阵 `redis` / `msg` / `elasticsearch` → `degrade`，
  其余未配置依赖与未知依赖回默认动作 `raise`。
- `MatrixFallbackFactory`：显式工厂（注入配置矩阵与可选指标器）。

低基数观测：动作计数经可选注入 `BaseMetrics` 记录；日志只写依赖、动作与异常类名，不打印异常
消息原文 / URL / 请求参数 / 凭据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.plugin import resolve_plugin
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.metrics.base import BaseMetrics

__all__ = [
    "DEFAULT_FALLBACK_ACTIONS",
    "DEFAULT_PROTECTED_DEPENDENCIES",
    "MATRIX_FALLBACK_PLUGIN_NAME",
    "FallbackMatrixOptions",
    "FallbackRule",
    "MatrixFallbackFactory",
    "MatrixFallbackPolicy",
]

MATRIX_FALLBACK_PLUGIN_NAME = "matrix"
"""降级矩阵真实实现插件名（`[fallback].provider`）。"""

DEFAULT_FALLBACK_ACTIONS: ConcurrentStableDict[str, FallbackAction] = ConcurrentStableDict(
    {
        "redis": FallbackAction.DEGRADE,
        "msg": FallbackAction.DEGRADE,
        "elasticsearch": FallbackAction.DEGRADE,
    }
)
"""内置默认降级矩阵（对应《架构设计 · 性能与安全》降级矩阵可降级行；其余依赖回 `raise`）。"""

DEFAULT_PROTECTED_DEPENDENCIES: ConcurrentStableList[str] = ConcurrentStableList(
    ("database", "minio", "mail_sms", "external_api")
)
"""内置受保护依赖（写 / 敏感路径不得配置非 `raise` 动作）。"""

_LOGGER = get_logger("bms")


@dataclass(frozen=True)
class FallbackRule(BaseValueObject):
    """单依赖降级规则。"""

    action: FallbackAction = FallbackAction.RAISE
    """依赖默认动作。"""

    exceptions: ConcurrentStableFrozenDict[str, FallbackAction] = field(
        default_factory=lambda: ConcurrentStableFrozenDict[str, FallbackAction]()
    )
    """异常类名（沿 MRO 匹配）→ 动作覆盖。"""


@dataclass(frozen=True)
class FallbackMatrixOptions(BaseValueObject):
    """降级矩阵选项：默认动作、依赖规则与受保护依赖集合。"""

    default_action: FallbackAction = FallbackAction.RAISE
    """未配置 / 未知依赖默认动作（本阶段固定 `raise`，fail-closed）。"""

    rules: ConcurrentStableFrozenDict[str, FallbackRule] = field(
        default_factory=lambda: ConcurrentStableFrozenDict[str, FallbackRule]()
    )
    """依赖标识 → 规则。"""

    protected_dependencies: ConcurrentStableFrozenSet[str] = field(
        default_factory=lambda: ConcurrentStableFrozenSet[str](DEFAULT_PROTECTED_DEPENDENCIES)
    )
    """受保护依赖集合（不得配置非 `raise` 动作）。"""

    def __post_init__(self) -> None:
        """校验矩阵选项（fail-fast；违规抛 `ConfigError`）。

        Raises:
            ConfigError: 默认动作非 `raise`、规则 / 异常键为空，或受保护依赖配置了非 `raise` 动作。
        """
        if self.default_action is not FallbackAction.RAISE:
            raise ConfigError("fallback.default_action 只允许 raise（未知 / 未配置依赖必须 fail-closed）")
        for dependency in self.protected_dependencies:
            if not dependency.strip():
                raise ConfigError("fallback 受保护依赖不得为空串")
        for dependency, rule in self.rules.items():
            if not dependency.strip():
                raise ConfigError("fallback 规则依赖标识不得为空")
            for exception_name in rule.exceptions:
                if not exception_name.strip():
                    raise ConfigError(f"fallback 规则 {dependency} 的异常类名不得为空")
            if dependency in self.protected_dependencies:
                if rule.action is not FallbackAction.RAISE:
                    raise ConfigError(f"受保护依赖 {dependency} 不得配置非 raise 动作：{rule.action.value}")
                for exception_name, action in rule.exceptions.items():
                    if action is not FallbackAction.RAISE:
                        raise ConfigError(
                            f"受保护依赖 {dependency} 的异常 {exception_name} 不得配置非 raise 动作：{action.value}"
                        )

    @classmethod
    def from_settings(cls, settings: Settings) -> FallbackMatrixOptions:
        """从 `[fallback]` 配置构造矩阵选项。

        Args:
            settings: 应用配置。

        Returns:
            FallbackMatrixOptions: 矩阵选项（构造期已校验）。

        Raises:
            ConfigError: 受保护依赖配置非 `raise` 动作，或其他选项非法。
        """
        section = settings.fallback
        rules: ConcurrentStableDict[str, FallbackRule] = ConcurrentStableDict()
        for dependency, rule_settings in section.rules.items():
            exceptions: ConcurrentStableDict[str, FallbackAction] = ConcurrentStableDict()
            for exception_name, action_name in rule_settings.exceptions.items():
                exceptions.set(exception_name, FallbackAction(action_name))
            rules.set(
                dependency,
                FallbackRule(
                    action=FallbackAction(rule_settings.action),
                    exceptions=ConcurrentStableFrozenDict({name: action for name, action in exceptions.items()}),
                ),
            )
        protected: ConcurrentStableSet[str] = ConcurrentStableSet(DEFAULT_PROTECTED_DEPENDENCIES)
        for dependency in section.extra_protected_dependencies:
            protected.add(dependency)
        protected_frozen = ConcurrentStableFrozenSet[str](item for item in protected)
        rules_frozen = ConcurrentStableFrozenDict[str, FallbackRule](
            {dependency: rule for dependency, rule in rules.items()}
        )
        return cls(
            default_action=FallbackAction(section.default_action),
            rules=rules_frozen,
            protected_dependencies=protected_frozen,
        )


class MatrixFallbackPolicy(BaseFallbackPolicy):
    """配置化降级矩阵策略（按依赖与异常类型返回动作；不接管调用链）。"""

    plugin_name: str = MATRIX_FALLBACK_PLUGIN_NAME
    auto_register: bool = False
    """经显式工厂登记（需注入配置矩阵与指标器，不参与自动收集）。"""

    def __init__(
        self,
        *,
        options: FallbackMatrixOptions | None = None,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化。

        Args:
            options: 降级矩阵选项（缺省用内置默认矩阵：`raise` 默认，redis/msg/ES → degrade）。
            metrics: 指标器（可选；为空跳过指标，指标异常不阻断业务）。
        """
        self._options = options if options is not None else FallbackMatrixOptions()
        self._metrics = metrics

    @property
    def options(self) -> FallbackMatrixOptions:
        """矩阵选项（供测试 / 装配核对）。

        Returns:
            FallbackMatrixOptions: 当前选项。
        """
        return self._options

    @property
    def metrics(self) -> BaseMetrics | None:
        """注入的指标器（未注入为 None）。

        Returns:
            BaseMetrics | None: 指标器。
        """
        return self._metrics

    def _resolve_action(self, dependency: str, exc: BaseException | None) -> FallbackAction:
        """按规则解析动作（纯函数，不记指标日志）。

        Args:
            dependency: 依赖标识。
            exc: 触发降级的异常（可选）。

        Returns:
            FallbackAction: 应采取的降级动作。
        """
        rule = self._options.rules.get(dependency)
        if rule is not None:
            if exc is not None:
                for exception_cls in type(exc).__mro__:
                    name = getattr(exception_cls, "__name__", "")
                    override = rule.exceptions.get(name)
                    if override is not None:
                        return override
            return rule.action
        built_in = DEFAULT_FALLBACK_ACTIONS.get(dependency)
        if built_in is not None:
            return built_in
        return self._options.default_action

    async def resolve(self, dependency: str, *, exc: BaseException | None = None) -> FallbackAction:
        """按依赖标识与异常类型返回降级动作。

        Args:
            dependency: 依赖标识（建议取 `DEPENDENCIES` 之一或 `service:<服务标识>`）。
            exc: 触发降级的异常（可选；按类名沿 MRO 匹配规则）。

        Returns:
            FallbackAction: 应采取的降级动作。
        """
        action = self._resolve_action(dependency, exc)
        error_type = type(exc).__name__ if exc is not None else ""
        if action is FallbackAction.RAISE:
            _LOGGER.info("fallback_action", dependency=dependency, action=action.value, error_type=error_type)
        else:
            _LOGGER.warning("fallback_action", dependency=dependency, action=action.value, error_type=error_type)
        await self._safe_counter(dependency, action)
        return action

    async def _safe_counter(self, dependency: str, action: FallbackAction) -> None:
        """安全记录降级动作计数（指标异常吞掉并 warning，不阻断业务）。

        Args:
            dependency: 依赖标识。
            action: 降级动作。
        """
        if self._metrics is None:
            return
        try:
            await self._metrics.counter(
                "bms_fallback_action_total",
                labels=ConcurrentStableDict({"dependency": dependency, "action": action.value}),
            )
        except Exception as exc:
            _LOGGER.warning(
                "fallback_metric_error",
                dependency=dependency,
                error_type=type(exc).__name__,
            )


class MatrixFallbackFactory(BasePluginFactory[MatrixFallbackPolicy]):
    """降级矩阵工厂（`fallback:matrix`，读 `[fallback]`）。"""

    plugin_key: str = "fallback"
    plugin_name: str = MATRIX_FALLBACK_PLUGIN_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（降级矩阵与指标实现选择）。
        """
        self._settings = settings

    def create(self, options: None = None) -> MatrixFallbackPolicy:
        """构造降级策略实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            MatrixFallbackPolicy: 配置化降级矩阵策略。

        Raises:
            ConfigError: 矩阵配置非法（受保护依赖非 raise 等，启动期拒启）。
        """
        _ = options
        matrix_options = FallbackMatrixOptions.from_settings(self._settings)
        metrics = cast(
            "BaseMetrics",
            resolve_plugin(
                "metrics",
                self._settings.metrics.provider,
                expected_version=BaseMetrics.contract_version,
            ),
        )
        return MatrixFallbackPolicy(options=matrix_options, metrics=metrics)
