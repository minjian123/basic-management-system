"""系统监控域服务：依赖状态聚合与 Grafana 入口解析。

- 依赖状态：复用统一健康检查注册表 `aggregate()`（并发 + `[health]` 两级超时 + 异常类名兜底），
  单项失败按项返回；注册表为 Null / 空或聚合抛错时抛 `93108`。
- Grafana 入口：经 `MonitorConfig.load`（租户 `sys_config` 优先，回落 `[monitor]`）解析；
  未启用 / 基址为空返回明确未启用与原因；启用且配置非法抛 `93107`；敏感值不返回、不落日志。
"""

from __future__ import annotations

from urllib.parse import urlsplit

from bms_core.config.base import BaseConfigSource
from bms_core.config.monitor_config import MonitorConfig
from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import GrafanaConfigUnavailableError, MonitorDependencyQueryFailedError
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.health.base import BaseHealthCheckRegistry
from bms_platform.domains.monitor.schemas.monitor import (
    MonitorDependenciesView,
    MonitorDependencyItem,
    MonitorGrafanaView,
)

__all__ = [
    "GRAFANA_MODE_IFRAME",
    "GRAFANA_MODE_REDIRECT",
    "GRAFANA_REASON_BASE_URL_MISSING",
    "GRAFANA_REASON_DISABLED",
    "MonitorDependencyService",
    "MonitorGrafanaService",
]

_LOGGER = get_logger("bms")

GRAFANA_REASON_DISABLED = "disabled"
"""Grafana 未启用原因码：开关关闭。"""

GRAFANA_REASON_BASE_URL_MISSING = "base_url_missing"
"""Grafana 未启用原因码：开关开启但基址为空。"""

GRAFANA_MODE_IFRAME = "iframe"
"""Grafana 入口形态：嵌入。"""

GRAFANA_MODE_REDIRECT = "redirect"
"""Grafana 入口形态：跳转。"""


class MonitorDependencyService(BaseFrameworkObject):
    """依赖状态聚合服务（复用健康检查注册表）。"""

    def __init__(self, registry: BaseHealthCheckRegistry) -> None:
        """初始化。

        Args:
            registry: 应用装配的健康检查注册表。
        """
        self._registry = registry

    async def query(self) -> MonitorDependenciesView:
        """聚合全部依赖检查项状态。

        Returns:
            MonitorDependenciesView: 依赖状态视图（单项失败按项返回）。

        Raises:
            MonitorDependencyQueryFailedError: 注册表为 Null / 空或聚合抛未预期异常（`93108` / 503）。
        """
        if isinstance(self._registry, BaseNullObject) or not self._registry.checks():
            _LOGGER.warning("monitor_dependency_registry_unavailable")
            raise MonitorDependencyQueryFailedError()
        try:
            report = await self._registry.aggregate()
        except Exception as exc:
            _LOGGER.warning("monitor_dependency_query_failed", error_type=type(exc).__name__)
            raise MonitorDependencyQueryFailedError() from exc
        required_by_key: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
        for check in self._registry.checks():
            required_by_key.set(check.key, bool(check.required))
        items: ConcurrentStableList[MonitorDependencyItem] = ConcurrentStableList()
        degraded: ConcurrentStableList[str] = ConcurrentStableList()
        for result in report.checks:
            items.add(
                MonitorDependencyItem(
                    name=result.name,
                    ok=result.ok,
                    error=result.error,
                    required=required_by_key.get(result.name, True),
                )
            )
            if not result.ok:
                degraded.add(f"{result.name}:{result.error or 'UnknownError'}")
        if degraded:
            _LOGGER.warning("monitor_dependencies_degraded", failed=",".join(degraded))
        return MonitorDependenciesView(ok=report.ok, checks=items)


class MonitorGrafanaService(BaseFrameworkObject):
    """Grafana 入口配置解析服务。"""

    def __init__(self, config_source: BaseConfigSource | None) -> None:
        """初始化。

        Args:
            config_source: 系统参数取数来源（None 表示全部回落 `[monitor]` 设置）。
        """
        self._config_source = config_source

    async def entry(self) -> MonitorGrafanaView:
        """解析 Grafana 入口信息。

        Returns:
            MonitorGrafanaView: 入口视图（未启用 / 未配置给出明确状态与原因）。

        Raises:
            GrafanaConfigUnavailableError: 开关开启、基址非空但配置非法（`93107` / 503）。
        """
        config = await MonitorConfig.load(self._config_source)
        embed_enabled = bool(config.grafana_embed_enabled)
        if not config.grafana_enabled:
            return _disabled_view(GRAFANA_REASON_DISABLED, embed_enabled)
        raw_base_url = config.grafana_base_url.strip()
        if not raw_base_url:
            return _disabled_view(GRAFANA_REASON_BASE_URL_MISSING, embed_enabled)
        base_url = _normalize_base_url(raw_base_url)
        dashboard_path = _normalize_dashboard_path(config.grafana_dashboard_path)
        mode = GRAFANA_MODE_IFRAME if embed_enabled else GRAFANA_MODE_REDIRECT
        url = f"{base_url}{dashboard_path}" if dashboard_path else base_url
        return MonitorGrafanaView(
            enabled=True,
            reason=None,
            mode=mode,
            url=url,
            base_url=base_url,
            embed_enabled=embed_enabled,
            dashboard_path=dashboard_path or None,
        )


def _disabled_view(reason: str, embed_enabled: bool) -> MonitorGrafanaView:
    """构造未启用视图（入口字段一律为 null）。

    Args:
        reason: 未启用原因码。
        embed_enabled: 配置的嵌入偏好开关。

    Returns:
        MonitorGrafanaView: 未启用视图。
    """
    return MonitorGrafanaView(
        enabled=False,
        reason=reason,
        mode=None,
        url=None,
        base_url=None,
        embed_enabled=embed_enabled,
        dashboard_path=None,
    )


def _has_unsafe_chars(value: str) -> bool:
    """是否含空白或控制字符（拒绝拼装异常 / 响应注入）。

    Args:
        value: 待校验字符串。

    Returns:
        bool: 命中为 True。
    """
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _normalize_base_url(raw: str) -> str:
    """校验并规范化 Grafana 基址（仅 http/https、无凭据 / 空白 / 查询 / 片段）。

    Args:
        raw: 去首尾空白后的基址。

    Returns:
        str: 去末尾 `/` 的规范化基址。

    Raises:
        GrafanaConfigUnavailableError: 配置非法（`93107` / 503）。
    """
    if _has_unsafe_chars(raw) or "\\" in raw:
        _LOGGER.warning("monitor_grafana_config_invalid", field="base_url")
        raise GrafanaConfigUnavailableError()
    try:
        parts = urlsplit(raw)
    except ValueError:
        _LOGGER.warning("monitor_grafana_config_invalid", field="base_url")
        raise GrafanaConfigUnavailableError() from None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        _LOGGER.warning("monitor_grafana_config_invalid", field="base_url")
        raise GrafanaConfigUnavailableError()
    if parts.username is not None or parts.password is not None:
        _LOGGER.warning("monitor_grafana_config_invalid", field="base_url", reason="credentials")
        raise GrafanaConfigUnavailableError()
    if parts.query or parts.fragment:
        _LOGGER.warning("monitor_grafana_config_invalid", field="base_url")
        raise GrafanaConfigUnavailableError()
    return raw.rstrip("/")


def _normalize_dashboard_path(raw: str) -> str:
    """校验并规范化默认看板路径（空表示仅基址）。

    Args:
        raw: 配置的看板路径。

    Returns:
        str: 规范化路径（空串或 `/` 开头的站内路径）。

    Raises:
        GrafanaConfigUnavailableError: 配置非法（`93107` / 503）。
    """
    path = raw.strip()
    if not path:
        return ""
    if _has_unsafe_chars(path) or "\\" in path or not path.startswith("/") or path.startswith("//"):
        _LOGGER.warning("monitor_grafana_config_invalid", field="dashboard_path")
        raise GrafanaConfigUnavailableError()
    return path
