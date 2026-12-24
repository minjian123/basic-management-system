"""备份管理系统参数（`backup.*`）读取与回落口径（01_02）。

- **唯一默认来源**：字段默认值与范围约束在 `bms_core.core.config.BackupSettings`（TOML 段 `[backup]`，
  可用 `BMS_BACKUP__<FIELD>` 环境变量覆盖）；本模块不维护第二份默认值表。
- **读取顺序**：租户 `sys_config` 生效值（经 `BaseConfigSource.get_many` 一次批量取 6 键）→
  缺失 / 空串 / 非法布尔 / 非整数 / 越界 / 配置源为空 / 取数异常时回落 `get_settings().backup` 对应字段。
- **不抛业务错**：所有失败分支记 `backup_config_fallback` 结构化告警（仅键名 / 原因，不含原值）并回落；
  不写库、不自行缓存（缓存由 `BaseConfigSource` 的配置缓存域承担）。
"""

from __future__ import annotations

from dataclasses import dataclass

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import BackupSettings, get_settings
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject

__all__ = [
    "BACKUP_CONFIG_KEYS",
    "DEFAULT_RETENTION_DAYS_KEY",
    "FAILURE_ALERT_ENABLED_KEY",
    "MAX_RETRIES_KEY",
    "OFFSITE_STORAGE_ENABLED_KEY",
    "RETRY_BACKOFF_SECONDS_KEY",
    "RUN_TIMEOUT_SECONDS_KEY",
    "BackupConfig",
]

_LOGGER = get_logger("bms")

DEFAULT_RETENTION_DAYS_KEY = "backup.default_retention_days"
"""备份默认保留天数参数键。"""

RUN_TIMEOUT_SECONDS_KEY = "backup.run_timeout_seconds"
"""单次备份执行超时参数键（秒）。"""

MAX_RETRIES_KEY = "backup.max_retries"
"""备份执行失败最大重试次数参数键。"""

RETRY_BACKOFF_SECONDS_KEY = "backup.retry_backoff_seconds"
"""失败重试退避基数参数键（秒）。"""

FAILURE_ALERT_ENABLED_KEY = "backup.failure_alert_enabled"
"""备份失败告警开关参数键。"""

OFFSITE_STORAGE_ENABLED_KEY = "backup.offsite_storage_enabled"
"""异机存储开关参数键。"""

BACKUP_CONFIG_KEYS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        DEFAULT_RETENTION_DAYS_KEY,
        RUN_TIMEOUT_SECONDS_KEY,
        MAX_RETRIES_KEY,
        RETRY_BACKOFF_SECONDS_KEY,
        FAILURE_ALERT_ENABLED_KEY,
        OFFSITE_STORAGE_ENABLED_KEY,
    )
)
"""`backup.*` 参数键固定顺序清单（一次 `get_many` 批量取数）。"""


@dataclass(frozen=True)
class BackupConfig(BaseValueObject):
    """备份管理生效参数（已解析；缺省值来自 `[backup]` 配置节）。"""

    default_retention_days: int
    """备份默认保留天数。"""

    run_timeout_seconds: int
    """单次备份执行超时（秒）。"""

    max_retries: int
    """备份执行失败最大重试次数（0=不重试）。"""

    retry_backoff_seconds: int
    """失败重试退避基数（秒）。"""

    failure_alert_enabled: bool
    """备份失败告警开关。"""

    offsite_storage_enabled: bool
    """异机存储开关。"""

    @classmethod
    def from_settings(cls, settings: BackupSettings) -> BackupConfig:
        """由 `[backup]` 部署级设置构造生效参数（全部字段取设置值）。

        Args:
            settings: `[backup]` 配置节（含环境变量覆盖后的生效值）。

        Returns:
            BackupConfig: 生效参数（全字段回落基准）。
        """
        return cls(
            default_retention_days=settings.default_retention_days,
            run_timeout_seconds=settings.run_timeout_seconds,
            max_retries=settings.max_retries,
            retry_backoff_seconds=settings.retry_backoff_seconds,
            failure_alert_enabled=settings.failure_alert_enabled,
            offsite_storage_enabled=settings.offsite_storage_enabled,
        )

    @classmethod
    async def load(cls, source: BaseConfigSource | None, *, defaults: BackupSettings | None = None) -> BackupConfig:
        """从系统参数源加载生效参数（失败 / 缺失 / 非法逐项回落 `[backup]` 设置）。

        Args:
            source: 系统参数取数实现（None 表示不接线，全部回落 `[backup]` 设置）。
            defaults: 回落基准设置（None 取 `get_settings().backup`，含环境变量覆盖）。

        Returns:
            BackupConfig: 生效参数；不抛业务错误。
        """
        base = defaults if defaults is not None else get_settings().backup
        if source is None:
            return cls.from_settings(base)
        try:
            values = await source.get_many(BACKUP_CONFIG_KEYS)
        except Exception as exc:
            _LOGGER.warning("backup_config_fallback", reason="source_error", error_type=type(exc).__name__)
            return cls.from_settings(base)
        return cls(
            default_retention_days=_resolve_int(base, values, DEFAULT_RETENTION_DAYS_KEY, "default_retention_days"),
            run_timeout_seconds=_resolve_int(base, values, RUN_TIMEOUT_SECONDS_KEY, "run_timeout_seconds"),
            max_retries=_resolve_int(base, values, MAX_RETRIES_KEY, "max_retries"),
            retry_backoff_seconds=_resolve_int(base, values, RETRY_BACKOFF_SECONDS_KEY, "retry_backoff_seconds"),
            failure_alert_enabled=_resolve_bool(base, values, FAILURE_ALERT_ENABLED_KEY, "failure_alert_enabled"),
            offsite_storage_enabled=_resolve_bool(base, values, OFFSITE_STORAGE_ENABLED_KEY, "offsite_storage_enabled"),
        )


def _resolve_int(
    defaults: BackupSettings,
    values: ConcurrentStableDict[str, str],
    key: str,
    attr: str,
) -> int:
    """解析整数参数值（缺失 / 非整数 / 越界回落 `[backup]` 设置并告警）。

    Args:
        defaults: `[backup]` 配置节（回落基准与范围约束来源）。
        values: 系统参数取数结果。
        key: 参数键。
        attr: `BackupSettings` 字段名。

    Returns:
        int: 生效值。
    """
    fallback = int(getattr(defaults, attr))
    raw = values.get(key)
    if raw is None or not str(raw).strip():
        _LOGGER.warning("backup_config_fallback", key=key, reason="missing")
        return fallback
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        _LOGGER.warning("backup_config_fallback", key=key, reason="invalid")
        return fallback
    try:
        validated = BackupSettings.model_validate({**defaults.model_dump(), attr: parsed})
    except ValueError:
        _LOGGER.warning("backup_config_fallback", key=key, reason="out_of_range")
        return fallback
    return int(getattr(validated, attr))


def _resolve_bool(
    defaults: BackupSettings,
    values: ConcurrentStableDict[str, str],
    key: str,
    attr: str,
) -> bool:
    """解析布尔参数值（缺失 / 空串 / 非法值回落 `[backup]` 设置并告警）。

    Args:
        defaults: `[backup]` 配置节（回落基准）。
        values: 系统参数取数结果。
        key: 参数键。
        attr: `BackupSettings` 字段名。

    Returns:
        bool: 生效值。
    """
    fallback = bool(getattr(defaults, attr))
    raw = values.get(key)
    if raw is None or not str(raw).strip():
        _LOGGER.warning("backup_config_fallback", key=key, reason="missing")
        return fallback
    normalized = str(raw).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    _LOGGER.warning("backup_config_fallback", key=key, reason="invalid")
    return fallback
