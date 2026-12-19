"""工作流引擎运行选项：解析 `[workflow_engine].options` 并校验线程池 / 超时范围。

- 默认值：`timeout_seconds = 10.0`（秒）、`max_workers = 4`；
- 允许数字或其数字字符串（兼容环境变量注入），拒绝布尔值、非法类型、越界与未知键；
- 校验失败抛 `PluginError`，由插件装配阶段拒启（fail-closed，不静默回落默认值）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenSet
from bms_core.core.exceptions import PluginError
from bms_core.core.objects import BaseValueObject

__all__ = [
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "MAX_WORKERS",
    "WorkflowEngineOptions",
]

DEFAULT_TIMEOUT_SECONDS = 10.0
"""单次引擎操作默认超时（秒）。"""

DEFAULT_MAX_WORKERS = 4
"""引擎专用线程池默认线程数。"""

MAX_TIMEOUT_SECONDS = 300.0
"""单次引擎操作超时上限（秒）。"""

MAX_WORKERS = 64
"""引擎专用线程池线程数上限。"""

_ALLOWED_KEYS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"timeout_seconds", "max_workers"})
"""允许的 `[workflow_engine].options` 键集。"""


def _parse_timeout(raw_value: object) -> float:
    """解析并校验超时秒数。

    Args:
        raw_value: 原始配置值（数字或数字字符串）。

    Returns:
        float: 合法超时秒数。

    Raises:
        PluginError: 类型非法、非有限数或越界。
    """
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, str)):
        raise PluginError("工作流引擎配置 timeout_seconds 必须为数字（秒）")
    try:
        value = float(raw_value)
    except ValueError as exc:
        raise PluginError("工作流引擎配置 timeout_seconds 必须为数字（秒）") from exc
    if not math.isfinite(value) or value <= 0 or value > MAX_TIMEOUT_SECONDS:
        raise PluginError(f"工作流引擎配置 timeout_seconds 必须在 (0, {MAX_TIMEOUT_SECONDS:g}] 内")
    return value


def _parse_max_workers(raw_value: object) -> int:
    """解析并校验线程池线程数。

    Args:
        raw_value: 原始配置值（整数或整数字符串）。

    Returns:
        int: 合法线程数。

    Raises:
        PluginError: 类型非法或越界。
    """
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, str)):
        raise PluginError("工作流引擎配置 max_workers 必须为整数")
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise PluginError("工作流引擎配置 max_workers 必须为整数") from exc
    if value < 1 or value > MAX_WORKERS:
        raise PluginError(f"工作流引擎配置 max_workers 必须在 [1, {MAX_WORKERS}] 内")
    return value


@dataclass(frozen=True)
class WorkflowEngineOptions(BaseValueObject):
    """工作流引擎运行选项（值对象）。"""

    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    """单次引擎操作超时（秒）。"""

    max_workers: int = DEFAULT_MAX_WORKERS
    """专用线程池线程数。"""

    @classmethod
    def from_selection(cls, options: ConcurrentStableDict[str, object]) -> WorkflowEngineOptions:
        """从配置 `options` 解析选项。

        Args:
            options: `[workflow_engine].options` 映射。

        Returns:
            WorkflowEngineOptions: 校验后的选项。

        Raises:
            PluginError: 出现未知键或取值非法。
        """
        for key in options:
            if key not in _ALLOWED_KEYS:
                raise PluginError(f"工作流引擎配置项未知：{key}（允许 timeout_seconds / max_workers）")
        timeout_raw = options.get("timeout_seconds")
        timeout_seconds = DEFAULT_TIMEOUT_SECONDS if timeout_raw is None else _parse_timeout(timeout_raw)
        workers_raw = options.get("max_workers")
        max_workers = DEFAULT_MAX_WORKERS if workers_raw is None else _parse_max_workers(workers_raw)
        return cls(timeout_seconds=timeout_seconds, max_workers=max_workers)
