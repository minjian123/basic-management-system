"""系统监控与缓存管理系统参数（`monitor.*`）读取与回落口径（01_02）。

- **唯一默认来源**：字段默认值在 `bms_core.core.config.MonitorSettings`（TOML 段 `[monitor]`，
  可用 `BMS_MONITOR__<FIELD>` 环境变量覆盖）；本模块不维护第二份默认值表。
- **读取顺序**：租户 `sys_config` 生效值（经 `BaseConfigSource.get_many` 一次批量取 8 键）→
  缺失 / 非法 / 配置源为空 / 取数异常时回落 `get_settings().monitor` 对应字段。
- **敏感地址**：`alert_recipients` / `alert_webhook_url` 仅取部署级设置，不从 `sys_config` 读取。
- **不抛业务错**：所有失败分支记 `monitor_config_fallback` 结构化告警（仅键名 / 原因，不含原值）并回落；
  不写库、不自行缓存（缓存由 `BaseConfigSource` 的配置缓存域承担）。
"""

from __future__ import annotations

from dataclasses import dataclass

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import MonitorSettings, get_settings
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject

__all__ = [
    "ALERT_ENABLED_KEY",
    "ALERT_SMS_ENABLED_KEY",
    "CACHE_ALLOWED_PREFIXES_KEY",
    "CACHE_REFRESH_DOMAINS_KEY",
    "GRAFANA_BASE_URL_KEY",
    "GRAFANA_DASHBOARD_PATH_KEY",
    "GRAFANA_EMBED_ENABLED_KEY",
    "GRAFANA_ENABLED_KEY",
    "MONITOR_CONFIG_KEYS",
    "MonitorConfig",
]

_LOGGER = get_logger("bms")

GRAFANA_ENABLED_KEY = "monitor.grafana.enabled"
"""Grafana 入口启用开关参数键。"""

GRAFANA_BASE_URL_KEY = "monitor.grafana.base_url"
"""Grafana 基址参数键。"""

GRAFANA_EMBED_ENABLED_KEY = "monitor.grafana.embed_enabled"
"""Grafana 嵌入形态开关参数键。"""

GRAFANA_DASHBOARD_PATH_KEY = "monitor.grafana.dashboard_path"
"""默认看板路径参数键。"""

CACHE_ALLOWED_PREFIXES_KEY = "monitor.cache.allowed_prefixes"
"""缓存前缀白名单收窄项参数键（逗号分隔；空=全量白名单）。"""

CACHE_REFRESH_DOMAINS_KEY = "monitor.cache.refresh_domains"
"""热数据刷新域收窄开关参数键（逗号分隔；空=全部已登记域）。"""

ALERT_ENABLED_KEY = "monitor.alert.enabled"
"""监控告警总开关参数键。"""

ALERT_SMS_ENABLED_KEY = "monitor.alert.sms_enabled"
"""短信告警通道开关参数键。"""

MONITOR_CONFIG_KEYS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        GRAFANA_ENABLED_KEY,
        GRAFANA_BASE_URL_KEY,
        GRAFANA_EMBED_ENABLED_KEY,
        GRAFANA_DASHBOARD_PATH_KEY,
        CACHE_ALLOWED_PREFIXES_KEY,
        CACHE_REFRESH_DOMAINS_KEY,
        ALERT_ENABLED_KEY,
        ALERT_SMS_ENABLED_KEY,
    )
)
"""`monitor.*` 可种子参数键固定顺序清单（一次 `get_many` 批量取数）。"""


@dataclass(frozen=True)
class MonitorConfig(BaseValueObject):
    """系统监控与缓存管理生效参数（已解析；缺省值来自 `[monitor]` 配置节）。"""

    grafana_enabled: bool
    """Grafana 入口启用开关。"""

    grafana_base_url: str
    """Grafana 基址（空=未配置）。"""

    grafana_embed_enabled: bool
    """Grafana 嵌入形态开关（true iframe / false 跳转）。"""

    grafana_dashboard_path: str
    """默认看板路径（空=仅基址）。"""

    cache_allowed_prefixes: str
    """缓存前缀白名单收窄项（逗号分隔；空=全量白名单）。"""

    cache_refresh_domains: str
    """热数据刷新域收窄开关（逗号分隔；空=全部已登记域）。"""

    alert_enabled: bool
    """监控告警总开关。"""

    alert_sms_enabled: bool
    """短信告警通道开关。"""

    alert_recipients: str
    """告警接收人（仅部署级配置，不从 `sys_config` 读取）。"""

    alert_webhook_url: str
    """群机器人告警地址（仅部署级配置，不从 `sys_config` 读取）。"""

    @classmethod
    def from_settings(cls, settings: MonitorSettings) -> MonitorConfig:
        """由 `[monitor]` 部署级设置构造生效参数（全部字段取设置值）。

        Args:
            settings: `[monitor]` 配置节（含环境变量覆盖后的生效值）。

        Returns:
            MonitorConfig: 生效参数（全字段回落基准）。
        """
        return cls(
            grafana_enabled=settings.grafana_enabled,
            grafana_base_url=settings.grafana_base_url,
            grafana_embed_enabled=settings.grafana_embed_enabled,
            grafana_dashboard_path=settings.grafana_dashboard_path,
            cache_allowed_prefixes=settings.cache_allowed_prefixes,
            cache_refresh_domains=settings.cache_refresh_domains,
            alert_enabled=settings.alert_enabled,
            alert_sms_enabled=settings.alert_sms_enabled,
            alert_recipients=settings.alert_recipients,
            alert_webhook_url=settings.alert_webhook_url,
        )

    @classmethod
    async def load(cls, source: BaseConfigSource | None, *, defaults: MonitorSettings | None = None) -> MonitorConfig:
        """从系统参数源加载生效参数（失败 / 缺失 / 非法逐项回落 `[monitor]` 设置）。

        Args:
            source: 系统参数取数实现（None 表示不接线，全部回落 `[monitor]` 设置）。
            defaults: 回落基准设置（None 取 `get_settings().monitor`，含环境变量覆盖）。

        Returns:
            MonitorConfig: 生效参数；不抛业务错误。
        """
        base = defaults if defaults is not None else get_settings().monitor
        if source is None:
            return cls.from_settings(base)
        try:
            values = await source.get_many(MONITOR_CONFIG_KEYS)
        except Exception as exc:
            _LOGGER.warning("monitor_config_fallback", reason="source_error", error_type=type(exc).__name__)
            return cls.from_settings(base)
        return cls(
            grafana_enabled=_resolve_bool(base, values, GRAFANA_ENABLED_KEY, "grafana_enabled"),
            grafana_base_url=_resolve_str(base, values, GRAFANA_BASE_URL_KEY, "grafana_base_url"),
            grafana_embed_enabled=_resolve_bool(base, values, GRAFANA_EMBED_ENABLED_KEY, "grafana_embed_enabled"),
            grafana_dashboard_path=_resolve_str(base, values, GRAFANA_DASHBOARD_PATH_KEY, "grafana_dashboard_path"),
            cache_allowed_prefixes=_resolve_str(base, values, CACHE_ALLOWED_PREFIXES_KEY, "cache_allowed_prefixes"),
            cache_refresh_domains=_resolve_str(base, values, CACHE_REFRESH_DOMAINS_KEY, "cache_refresh_domains"),
            alert_enabled=_resolve_bool(base, values, ALERT_ENABLED_KEY, "alert_enabled"),
            alert_sms_enabled=_resolve_bool(base, values, ALERT_SMS_ENABLED_KEY, "alert_sms_enabled"),
            alert_recipients=base.alert_recipients,
            alert_webhook_url=base.alert_webhook_url,
        )


def _resolve_bool(
    defaults: MonitorSettings,
    values: ConcurrentStableDict[str, str],
    key: str,
    attr: str,
) -> bool:
    """解析布尔参数值（缺失 / 空串 / 非法值回落 `[monitor]` 设置并告警）。

    Args:
        defaults: `[monitor]` 配置节（回落基准）。
        values: 系统参数取数结果。
        key: 参数键。
        attr: `MonitorSettings` 字段名。

    Returns:
        bool: 生效值。
    """
    fallback = bool(getattr(defaults, attr))
    raw = values.get(key)
    if raw is None or not str(raw).strip():
        _LOGGER.warning("monitor_config_fallback", key=key, reason="missing")
        return fallback
    normalized = str(raw).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    _LOGGER.warning("monitor_config_fallback", key=key, reason="invalid")
    return fallback


def _resolve_str(
    defaults: MonitorSettings,
    values: ConcurrentStableDict[str, str],
    key: str,
    attr: str,
) -> str:
    """解析字符串参数值（缺失回落 `[monitor]` 设置并告警；空串视为有效值）。

    Args:
        defaults: `[monitor]` 配置节（回落基准）。
        values: 系统参数取数结果。
        key: 参数键。
        attr: `MonitorSettings` 字段名。

    Returns:
        str: 生效值。
    """
    fallback = str(getattr(defaults, attr))
    raw = values.get(key)
    if raw is None:
        _LOGGER.warning("monitor_config_fallback", key=key, reason="missing")
        return fallback
    return str(raw)
