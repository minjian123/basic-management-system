"""开放接口与网络回调系统参数（`open.*`）读取与回落口径（01_04）。

- **唯一默认来源**：字段默认值与范围约束在 `bms_core.core.config.OpenSettings`（TOML 段 `[open]`，
  可用 `BMS_OPEN__<FIELD>` 环境变量覆盖）；本模块不维护第二份默认值表。
- **读取顺序**：租户 `sys_config` 生效值（经 `BaseConfigSource.get_many` 一次批量取 12 键）→
  缺失 / 空串 / 非整数 / 越界 / 配置源为空 / 取数异常时回落 `get_settings().open` 对应字段。
- **不抛业务错**：所有失败分支记 `open_config_fallback` 结构化告警（仅键名 / 原因，不含原值）并回落；
  不写库、不自行缓存（缓存由 `BaseConfigSource` 的配置缓存域承担）。
"""

from __future__ import annotations

from dataclasses import dataclass

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import OpenSettings, get_settings
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject

__all__ = [
    "ACCESS_TOKEN_TTL_SECONDS_KEY",
    "ALERT_FAILURE_RATE_PERCENT_KEY",
    "ALERT_WINDOW_SECONDS_KEY",
    "LOG_RETENTION_DAYS_KEY",
    "LOG_THRESHOLD_DAYS_KEY",
    "OPEN_CONFIG_KEYS",
    "QUOTA_ALERT_THRESHOLD_PERCENT_KEY",
    "RATE_LIMIT_MAX_REQUESTS_KEY",
    "RATE_LIMIT_WINDOW_SECONDS_KEY",
    "WEBHOOK_BACKOFF_BASE_SECONDS_KEY",
    "WEBHOOK_FAIL_THRESHOLD_KEY",
    "WEBHOOK_MAX_RETRIES_KEY",
    "WEBHOOK_TIMEOUT_SECONDS_KEY",
    "OpenConfig",
]

_LOGGER = get_logger("bms")

ACCESS_TOKEN_TTL_SECONDS_KEY = "open.access_token_ttl_seconds"
"""访问令牌有效期参数键（秒）。"""

RATE_LIMIT_MAX_REQUESTS_KEY = "open.rate_limit.max_requests"
"""按应用限流档位：窗口内最大请求数参数键。"""

RATE_LIMIT_WINDOW_SECONDS_KEY = "open.rate_limit.window_seconds"
"""按应用限流窗口参数键（秒）。"""

QUOTA_ALERT_THRESHOLD_PERCENT_KEY = "open.quota.alert_threshold_percent"
"""租户开放接口调用量配额告警阈值参数键（百分比）。"""

WEBHOOK_TIMEOUT_SECONDS_KEY = "open.webhook.timeout_seconds"
"""网络回调推送超时参数键（秒）。"""

WEBHOOK_BACKOFF_BASE_SECONDS_KEY = "open.webhook.backoff_base_seconds"
"""网络回调指数退避基数参数键（秒）。"""

WEBHOOK_MAX_RETRIES_KEY = "open.webhook.max_retries"
"""网络回调最大重试次数参数键（不含首次投递）。"""

WEBHOOK_FAIL_THRESHOLD_KEY = "open.webhook.fail_threshold"
"""网络回调连续失败自动停用阈值参数键。"""

LOG_THRESHOLD_DAYS_KEY = "open.log.threshold_days"
"""调用日志热表保留 / 归档阈值天数参数键。"""

LOG_RETENTION_DAYS_KEY = "open.log.retention_days"
"""调用日志归档库保留天数参数键。"""

ALERT_FAILURE_RATE_PERCENT_KEY = "open.alert.failure_rate_percent"
"""开放接口调用失败率告警阈值参数键（百分比）。"""

ALERT_WINDOW_SECONDS_KEY = "open.alert.window_seconds"
"""开放接口调用失败率告警统计窗口参数键（秒）。"""

OPEN_CONFIG_KEYS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        ACCESS_TOKEN_TTL_SECONDS_KEY,
        RATE_LIMIT_MAX_REQUESTS_KEY,
        RATE_LIMIT_WINDOW_SECONDS_KEY,
        QUOTA_ALERT_THRESHOLD_PERCENT_KEY,
        WEBHOOK_TIMEOUT_SECONDS_KEY,
        WEBHOOK_BACKOFF_BASE_SECONDS_KEY,
        WEBHOOK_MAX_RETRIES_KEY,
        WEBHOOK_FAIL_THRESHOLD_KEY,
        LOG_THRESHOLD_DAYS_KEY,
        LOG_RETENTION_DAYS_KEY,
        ALERT_FAILURE_RATE_PERCENT_KEY,
        ALERT_WINDOW_SECONDS_KEY,
    )
)
"""`open.*` 参数键固定顺序清单（一次 `get_many` 批量取数）。"""


@dataclass(frozen=True)
class OpenConfig(BaseValueObject):
    """开放接口与网络回调生效参数（已解析；缺省值来自 `[open]` 配置节）。"""

    access_token_ttl_seconds: int
    """开放接口访问令牌有效期（秒）。"""

    rate_limit_max_requests: int
    """单应用默认限流档位：窗口内最大请求数。"""

    rate_limit_window_seconds: int
    """单应用默认限流窗口（秒）。"""

    quota_alert_threshold_percent: int
    """租户开放接口调用量配额告警阈值（百分比）。"""

    webhook_timeout_seconds: int
    """网络回调出站推送单次超时（秒）。"""

    webhook_backoff_base_seconds: int
    """网络回调指数退避基数（秒）。"""

    webhook_max_retries: int
    """网络回调最大重试次数（不含首次投递）。"""

    webhook_fail_threshold: int
    """网络回调连续失败自动停用阈值。"""

    log_threshold_days: int
    """调用日志热表保留 / 归档阈值天数。"""

    log_retention_days: int
    """调用日志归档库保留天数。"""

    alert_failure_rate_percent: int
    """开放接口调用失败率告警阈值（百分比）。"""

    alert_window_seconds: int
    """开放接口调用失败率告警统计窗口（秒）。"""

    @classmethod
    def from_settings(cls, settings: OpenSettings) -> OpenConfig:
        """由 `[open]` 部署级设置构造生效参数（全部字段取设置值）。

        Args:
            settings: `[open]` 配置节（含环境变量覆盖后的生效值）。

        Returns:
            OpenConfig: 生效参数（全字段回落基准）。
        """
        return cls(
            access_token_ttl_seconds=settings.access_token_ttl_seconds,
            rate_limit_max_requests=settings.rate_limit_max_requests,
            rate_limit_window_seconds=settings.rate_limit_window_seconds,
            quota_alert_threshold_percent=settings.quota_alert_threshold_percent,
            webhook_timeout_seconds=settings.webhook_timeout_seconds,
            webhook_backoff_base_seconds=settings.webhook_backoff_base_seconds,
            webhook_max_retries=settings.webhook_max_retries,
            webhook_fail_threshold=settings.webhook_fail_threshold,
            log_threshold_days=settings.log_threshold_days,
            log_retention_days=settings.log_retention_days,
            alert_failure_rate_percent=settings.alert_failure_rate_percent,
            alert_window_seconds=settings.alert_window_seconds,
        )

    @classmethod
    async def load(cls, source: BaseConfigSource | None, *, defaults: OpenSettings | None = None) -> OpenConfig:
        """从系统参数源加载生效参数（失败 / 缺失 / 非法逐项回落 `[open]` 设置）。

        Args:
            source: 系统参数取数实现（None 表示不接线，全部回落 `[open]` 设置）。
            defaults: 回落基准设置（None 取 `get_settings().open`，含环境变量覆盖）。

        Returns:
            OpenConfig: 生效参数；不抛业务错误。
        """
        base = defaults if defaults is not None else get_settings().open
        if source is None:
            return cls.from_settings(base)
        try:
            values = await source.get_many(OPEN_CONFIG_KEYS)
        except Exception as exc:
            _LOGGER.warning("open_config_fallback", reason="source_error", error_type=type(exc).__name__)
            return cls.from_settings(base)
        return cls(
            access_token_ttl_seconds=_resolve(base, values, ACCESS_TOKEN_TTL_SECONDS_KEY, "access_token_ttl_seconds"),
            rate_limit_max_requests=_resolve(base, values, RATE_LIMIT_MAX_REQUESTS_KEY, "rate_limit_max_requests"),
            rate_limit_window_seconds=_resolve(
                base, values, RATE_LIMIT_WINDOW_SECONDS_KEY, "rate_limit_window_seconds"
            ),
            quota_alert_threshold_percent=_resolve(
                base, values, QUOTA_ALERT_THRESHOLD_PERCENT_KEY, "quota_alert_threshold_percent"
            ),
            webhook_timeout_seconds=_resolve(base, values, WEBHOOK_TIMEOUT_SECONDS_KEY, "webhook_timeout_seconds"),
            webhook_backoff_base_seconds=_resolve(
                base, values, WEBHOOK_BACKOFF_BASE_SECONDS_KEY, "webhook_backoff_base_seconds"
            ),
            webhook_max_retries=_resolve(base, values, WEBHOOK_MAX_RETRIES_KEY, "webhook_max_retries"),
            webhook_fail_threshold=_resolve(base, values, WEBHOOK_FAIL_THRESHOLD_KEY, "webhook_fail_threshold"),
            log_threshold_days=_resolve(base, values, LOG_THRESHOLD_DAYS_KEY, "log_threshold_days"),
            log_retention_days=_resolve(base, values, LOG_RETENTION_DAYS_KEY, "log_retention_days"),
            alert_failure_rate_percent=_resolve(
                base, values, ALERT_FAILURE_RATE_PERCENT_KEY, "alert_failure_rate_percent"
            ),
            alert_window_seconds=_resolve(base, values, ALERT_WINDOW_SECONDS_KEY, "alert_window_seconds"),
        )


def _resolve(
    defaults: OpenSettings,
    values: ConcurrentStableDict[str, str],
    key: str,
    attr: str,
) -> int:
    """解析单个参数值（缺失 / 空串 / 非整数 / 越界回落 `[open]` 设置并告警）。

    Args:
        defaults: `[open]` 配置节（回落基准与范围约束来源）。
        values: 系统参数取数结果。
        key: 参数键。
        attr: `OpenSettings` 字段名。

    Returns:
        int: 生效值。
    """
    fallback = int(getattr(defaults, attr))
    raw = values.get(key)
    if raw is None or not str(raw).strip():
        _LOGGER.warning("open_config_fallback", key=key, reason="missing")
        return fallback
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        _LOGGER.warning("open_config_fallback", key=key, reason="invalid")
        return fallback
    try:
        validated = OpenSettings.model_validate({**defaults.model_dump(), attr: parsed})
    except ValueError:
        _LOGGER.warning("open_config_fallback", key=key, reason="out_of_range")
        return fallback
    return int(getattr(validated, attr))
