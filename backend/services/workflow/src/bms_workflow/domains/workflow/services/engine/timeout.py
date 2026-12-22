"""待办超时策略：全局参数读取（短缓存）与截止时间计算（04_02）。

- 全局阈值 `wf.task_timeout_days` 经 `config_source`（`BaseConfigSource`）读取，失败 / 缺失 /
  非法一律回落 0（不启用），不阻断业务；
- 节点级 `bms:timeoutValue` / `bms:timeoutUnit`（`day` / `hour`）优先于全局天数；
- 进程内短缓存 30 秒（可注入时钟），参数变更在缓存期内不影响新建待办；
- 本模块只做纯计算与取数，不写库、不涉及事务。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject, BaseValueObject
from bms_core.models.base import utc_now
from bms_workflow.domains.workflow.services.assignee.config import NodeConfig

__all__ = [
    "TIMEOUT_CONFIG_KEY",
    "TIMEOUT_DEFAULT_TTL_SECONDS",
    "TIMEOUT_UNIT_DAY",
    "TIMEOUT_UNIT_HOUR",
    "WorkflowTimeoutPolicy",
    "compute_task_deadline",
]

TIMEOUT_CONFIG_KEY = "wf.task_timeout_days"
"""待办超时全局阈值参数键（平台默认种子 `0`；租户可覆盖）。"""

TIMEOUT_DEFAULT_TTL_SECONDS = 30
"""全局参数进程内缓存时长（秒）。"""

TIMEOUT_UNIT_DAY = "day"
"""节点超时单位：天（`bms:timeoutUnit` 闭集之一）。"""

TIMEOUT_UNIT_HOUR = "hour"
"""节点超时单位：小时（`bms:timeoutUnit` 闭集之一）。"""

_LOGGER = get_logger("bms.workflow.engine")


@dataclass(frozen=True)
class _CachedTimeout(BaseValueObject):
    """全局超时天数缓存项。"""

    expires_at: datetime
    """缓存过期时刻（UTC naive）。"""

    days: int
    """解析后的正整数天数（0 表示不启用）。"""


def _parse_positive_int(raw: str) -> int:
    """解析非负整数参数（仅接受十进制数字文本，其余回落 0）。

    Args:
        raw: 参数原文。

    Returns:
        int: 正整数返回该值；`0` / 空 / 非整数 / 负数回落 0。
    """
    text = raw.strip()
    if not text or not text.isdigit():
        return 0
    value = int(text)
    return value if value > 0 else 0


def _node_timeout_delta(config: NodeConfig) -> timedelta | None:
    """解析节点级超时（`day` / `hour`）；未配置 / 非法返回 None。

    Args:
        config: 节点配置（快照解码）。

    Returns:
        timedelta | None: 节点超时时长；None 表示未配置节点级超时。
    """
    value_text = config.timeout_value.strip()
    unit_text = config.timeout_unit.strip()
    if not value_text or not value_text.isdigit():
        return None
    value = int(value_text)
    if value <= 0:
        return None
    if unit_text == TIMEOUT_UNIT_DAY:
        return timedelta(days=value)
    if unit_text == TIMEOUT_UNIT_HOUR:
        return timedelta(hours=value)
    return None


def compute_task_deadline(
    config: NodeConfig,
    *,
    now: datetime,
    global_timeout_days: int,
) -> datetime | None:
    """计算待办截止时间（节点优先、全局兜底、未启用为空）。

    Args:
        config: 节点配置（含超时原文）。
        now: 任务物化基准时刻（UTC naive）。
        global_timeout_days: 全局阈值天数（≤0 表示不启用）。

    Returns:
        datetime | None: 截止时间（UTC naive）；均未启用返回 None。
    """
    node_delta = _node_timeout_delta(config)
    if node_delta is not None:
        return now + node_delta
    if global_timeout_days > 0:
        return now + timedelta(days=global_timeout_days)
    return None


class WorkflowTimeoutPolicy(BaseFrameworkObject):
    """全局待办超时阈值读取策略（配置源 + 进程内短缓存 + 降级）。"""

    def __init__(
        self,
        source: BaseConfigSource | None,
        *,
        ttl_seconds: int = TIMEOUT_DEFAULT_TTL_SECONDS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """初始化策略。

        Args:
            source: 系统参数取数源（None 表示不读取，恒 0）。
            ttl_seconds: 缓存时长（秒；0 表示不缓存）。
            clock: UTC 时钟（测试可注入）。
        """
        self._source = source
        self._ttl_seconds = max(0, int(ttl_seconds))
        self._clock = clock
        self._cached: _CachedTimeout | None = None

    def invalidate(self) -> None:
        """清空进程内缓存（参数变更即时生效 / 测试用）。"""
        self._cached = None

    async def global_timeout_days(self) -> int:
        """读取全局待办超时阈值天数（缓存命中直接返回；异常降级 0）。

        Returns:
            int: 正整数天数；未配置 / 非法 / 源不可用回落 0（不启用）。
        """
        now = self._clock()
        cached = self._cached
        if cached is not None and now < cached.expires_at:
            return cached.days
        days = 0
        source = self._source
        if source is not None:
            try:
                values = await source.get_many(ConcurrentStableList((TIMEOUT_CONFIG_KEY,)))
                days = _parse_positive_int(values.get(TIMEOUT_CONFIG_KEY, ""))
            except Exception as exc:
                _LOGGER.warning("workflow_timeout_config_degraded", key=TIMEOUT_CONFIG_KEY, error=type(exc).__name__)
                days = 0
        self._cached = _CachedTimeout(expires_at=now + timedelta(seconds=self._ttl_seconds), days=days)
        return days
