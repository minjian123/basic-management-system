"""监控与备份配置节、平台默认参数种子与回落读取（01_02；Kiwi 3640）。

覆盖：
- `MonitorSettings` 10 字段与 `BackupSettings` 6 字段默认值 / 范围边界；
- `Settings` 读取 `[monitor]` / `[backup]` 配置节；`BMS_MONITOR__*` / `BMS_BACKUP__*` 环境变量覆盖；
- `MonitorConfig.load` / `BackupConfig.load` 合法 / 缺失 / 空串 / 非法布尔 / 非整数 / 越界 /
  配置源为空 / 取数异常逐项回落；监控敏感地址仅取部署级基准；
- `PLATFORM_CONFIG_DEFAULTS` 14 个 `monitor.*` / `backup.*` 种子与 `[monitor]` / `[backup]` 默认值一致。
"""

from __future__ import annotations

from typing import cast

import pytest
from pydantic import ValidationError

from bms_core.config.backup_config import (
    BACKUP_CONFIG_KEYS,
    DEFAULT_RETENTION_DAYS_KEY,
    FAILURE_ALERT_ENABLED_KEY,
    MAX_RETRIES_KEY,
    OFFSITE_STORAGE_ENABLED_KEY,
    RETRY_BACKOFF_SECONDS_KEY,
    RUN_TIMEOUT_SECONDS_KEY,
    BackupConfig,
)
from bms_core.config.monitor_config import (
    ALERT_ENABLED_KEY,
    ALERT_SMS_ENABLED_KEY,
    CACHE_ALLOWED_PREFIXES_KEY,
    CACHE_REFRESH_DOMAINS_KEY,
    GRAFANA_BASE_URL_KEY,
    GRAFANA_DASHBOARD_PATH_KEY,
    GRAFANA_EMBED_ENABLED_KEY,
    GRAFANA_ENABLED_KEY,
    MONITOR_CONFIG_KEYS,
    MonitorConfig,
)
from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import BackupSettings, MonitorSettings, load_settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3640)

_MONITOR_DEFAULTS: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {
        "grafana_enabled": False,
        "grafana_base_url": "",
        "grafana_embed_enabled": False,
        "grafana_dashboard_path": "",
        "cache_allowed_prefixes": "",
        "cache_refresh_domains": "",
        "alert_enabled": True,
        "alert_sms_enabled": False,
        "alert_recipients": "",
        "alert_webhook_url": "",
    }
)
"""确认的 `MonitorSettings` 默认值。"""

_BACKUP_DEFAULTS: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {
        "default_retention_days": 30,
        "run_timeout_seconds": 3600,
        "max_retries": 3,
        "retry_backoff_seconds": 30,
        "failure_alert_enabled": True,
        "offsite_storage_enabled": False,
    }
)
"""确认的 `BackupSettings` 默认值。"""

_BACKUP_BOUNDS: ConcurrentStableDict[str, tuple[int, int]] = ConcurrentStableDict(
    {
        "default_retention_days": (1, 3650),
        "run_timeout_seconds": (60, 86400),
        "max_retries": (0, 10),
        "retry_backoff_seconds": (1, 3600),
    }
)

_MONITOR_KEY_TO_ATTR: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        GRAFANA_ENABLED_KEY: "grafana_enabled",
        GRAFANA_BASE_URL_KEY: "grafana_base_url",
        GRAFANA_EMBED_ENABLED_KEY: "grafana_embed_enabled",
        GRAFANA_DASHBOARD_PATH_KEY: "grafana_dashboard_path",
        CACHE_ALLOWED_PREFIXES_KEY: "cache_allowed_prefixes",
        CACHE_REFRESH_DOMAINS_KEY: "cache_refresh_domains",
        ALERT_ENABLED_KEY: "alert_enabled",
        ALERT_SMS_ENABLED_KEY: "alert_sms_enabled",
    }
)

_BACKUP_KEY_TO_ATTR: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        DEFAULT_RETENTION_DAYS_KEY: "default_retention_days",
        RUN_TIMEOUT_SECONDS_KEY: "run_timeout_seconds",
        MAX_RETRIES_KEY: "max_retries",
        RETRY_BACKOFF_SECONDS_KEY: "retry_backoff_seconds",
        FAILURE_ALERT_ENABLED_KEY: "failure_alert_enabled",
        OFFSITE_STORAGE_ENABLED_KEY: "offsite_storage_enabled",
    }
)


class _MapSource:
    """配置源替身：返回给定映射。"""

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        self._values = values
        self.requested: ConcurrentStableList[str] = ConcurrentStableList()

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        self.requested = ConcurrentStableList(keys)
        return ConcurrentStableDict({key: self._values[key] for key in keys if key in self._values})


class _BoomSource:
    """配置源替身：取数抛异常（模拟源异常）。"""

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        _ = keys
        raise RuntimeError("配置源不可用")


class TestMonitorAndBackupSettings(UnitCase):
    """`[monitor]` / `[backup]` 配置节模型：默认值、边界与环境变量覆盖。"""

    def test_defaults_match_confirmed_values(self) -> None:
        """`MonitorSettings` 10 字段与 `BackupSettings` 6 字段默认值与确认口径一致。"""
        monitor = MonitorSettings()
        for attr, value in _MONITOR_DEFAULTS.items():
            assert getattr(monitor, attr) == value
        backup = BackupSettings()
        for attr, value in _BACKUP_DEFAULTS.items():
            assert getattr(backup, attr) == value

    def test_backup_bounds_accept_edges_and_reject_out_of_range(self) -> None:
        """备份整数字段端点通过；低于下限 / 高于上限均抛校验错误。"""
        base = BackupSettings().model_dump()
        for attr, (low, high) in _BACKUP_BOUNDS.items():
            assert getattr(BackupSettings.model_validate({**base, attr: low}), attr) == low
            assert getattr(BackupSettings.model_validate({**base, attr: high}), attr) == high
            with pytest.raises(ValidationError):
                BackupSettings.model_validate({**base, attr: low - 1})
            with pytest.raises(ValidationError):
                BackupSettings.model_validate({**base, attr: high + 1})

    def test_settings_loads_sections_and_env_override(self) -> None:
        """`Settings` 读取 `[monitor]` / `[backup]` 默认值；环境变量覆盖生效字段。"""
        base = load_settings()
        assert base.monitor.grafana_enabled is False
        assert base.monitor.grafana_base_url == ""
        assert base.monitor.alert_enabled is True
        assert base.backup.default_retention_days == 30
        assert base.backup.offsite_storage_enabled is False

        self.monkeypatch.setenv("BMS_MONITOR__GRAFANA_ENABLED", "true")
        self.monkeypatch.setenv("BMS_MONITOR__ALERT_WEBHOOK_URL", "https://hooks.example/alert")
        self.monkeypatch.setenv("BMS_BACKUP__MAX_RETRIES", "5")
        overridden = load_settings()
        assert overridden.monitor.grafana_enabled is True
        assert overridden.monitor.alert_webhook_url == "https://hooks.example/alert"
        assert overridden.backup.max_retries == 5
        assert overridden.backup.default_retention_days == 30


class TestMonitorConfigLoad(UnitCase):
    """`MonitorConfig.load` 读取与回落口径。"""

    def test_keys_and_order_match_settings_fields(self) -> None:
        """8 个可种子键固定顺序，与 `MonitorSettings` 字段一一对应且不含敏感地址键。"""
        assert len(MONITOR_CONFIG_KEYS) == 8
        assert len(set(MONITOR_CONFIG_KEYS)) == 8
        for attr in _MONITOR_KEY_TO_ATTR.values():
            assert attr in MonitorSettings.model_fields
        assert list(_MONITOR_KEY_TO_ATTR) == list(MONITOR_CONFIG_KEYS)
        assert "alert.recipients" not in " ".join(MONITOR_CONFIG_KEYS)
        assert "alert.webhook_url" not in " ".join(MONITOR_CONFIG_KEYS)

    async def test_none_source_returns_settings_values(self) -> None:
        """配置源为空时返回 `[monitor]` 设置（可注入默认设置，含敏感地址）。"""
        defaults = MonitorSettings(
            grafana_enabled=True,
            grafana_base_url="https://grafana.example",
            alert_recipients="ops@example.com",
            alert_webhook_url="https://hooks.example/alert",
        )
        loaded = await MonitorConfig.load(None, defaults=defaults)

        assert loaded == MonitorConfig.from_settings(defaults)
        assert loaded.alert_recipients == "ops@example.com"
        assert loaded.alert_webhook_url == "https://hooks.example/alert"

    async def test_valid_values_override_defaults_and_keep_sensitive_addresses(self) -> None:
        """全部非敏感键合法时一次批量取数并逐项覆盖；敏感地址保持部署级基准。"""
        defaults = MonitorSettings(alert_recipients="ops@example.com", alert_webhook_url="https://hooks.example/alert")
        values = ConcurrentStableDict[str, str](
            {
                GRAFANA_ENABLED_KEY: "true",
                GRAFANA_BASE_URL_KEY: "http://localhost:3000",
                GRAFANA_EMBED_ENABLED_KEY: "TRUE",
                GRAFANA_DASHBOARD_PATH_KEY: "/d/bms",
                CACHE_ALLOWED_PREFIXES_KEY: "bms:demo:dict,bms:demo:config",
                CACHE_REFRESH_DOMAINS_KEY: "dict,config",
                ALERT_ENABLED_KEY: " false ",
                ALERT_SMS_ENABLED_KEY: "true",
            }
        )
        source = _MapSource(values)

        loaded = await MonitorConfig.load(cast("object", source), defaults=defaults)  # type: ignore[arg-type]

        assert list(source.requested) == list(MONITOR_CONFIG_KEYS)
        assert loaded.grafana_enabled is True
        assert loaded.grafana_base_url == "http://localhost:3000"
        assert loaded.grafana_embed_enabled is True
        assert loaded.grafana_dashboard_path == "/d/bms"
        assert loaded.cache_allowed_prefixes == "bms:demo:dict,bms:demo:config"
        assert loaded.cache_refresh_domains == "dict,config"
        assert loaded.alert_enabled is False
        assert loaded.alert_sms_enabled is True
        assert loaded.alert_recipients == "ops@example.com"
        assert loaded.alert_webhook_url == "https://hooks.example/alert"

    async def test_missing_invalid_and_blank_fall_back_per_field(self) -> None:
        """缺失 / 空串 / 非法布尔逐项回落默认字段；空串字符串视为有效值。"""
        defaults = MonitorSettings(grafana_dashboard_path="/default", alert_recipients="ops@example.com")
        values = ConcurrentStableDict[str, str](
            {
                GRAFANA_ENABLED_KEY: "not-bool",
                GRAFANA_BASE_URL_KEY: " ",
                # GRAFANA_EMBED_ENABLED_KEY 缺失
                # GRAFANA_DASHBOARD_PATH_KEY 缺失
                CACHE_ALLOWED_PREFIXES_KEY: "bms:demo:dict",
                CACHE_REFRESH_DOMAINS_KEY: "",
                ALERT_ENABLED_KEY: " ",
                ALERT_SMS_ENABLED_KEY: "true",
            }
        )

        loaded = await MonitorConfig.load(cast("object", _MapSource(values)), defaults=defaults)  # type: ignore[arg-type]

        assert loaded.grafana_enabled == defaults.grafana_enabled
        assert loaded.grafana_base_url == " "
        assert loaded.grafana_embed_enabled == defaults.grafana_embed_enabled
        assert loaded.grafana_dashboard_path == "/default"
        assert loaded.cache_allowed_prefixes == "bms:demo:dict"
        assert loaded.cache_refresh_domains == ""
        assert loaded.alert_enabled == defaults.alert_enabled
        assert loaded.alert_sms_enabled is True
        assert loaded.alert_recipients == "ops@example.com"

    async def test_source_exception_falls_back_to_defaults(self) -> None:
        """配置源取数抛异常时整体回落 `[monitor]` 设置。"""
        defaults = MonitorSettings(grafana_enabled=True, alert_recipients="ops@example.com")
        loaded = await MonitorConfig.load(cast("object", _BoomSource()), defaults=defaults)  # type: ignore[arg-type]

        assert loaded == MonitorConfig.from_settings(defaults)


class TestBackupConfigLoad(UnitCase):
    """`BackupConfig.load` 读取与回落口径。"""

    def test_keys_and_order_match_settings_fields(self) -> None:
        """6 个键固定顺序，与 `BackupSettings` 字段一一对应。"""
        assert len(BACKUP_CONFIG_KEYS) == 6
        assert len(set(BACKUP_CONFIG_KEYS)) == 6
        for attr in _BACKUP_KEY_TO_ATTR.values():
            assert attr in BackupSettings.model_fields
        assert list(_BACKUP_KEY_TO_ATTR) == list(BACKUP_CONFIG_KEYS)

    async def test_none_source_returns_settings_values(self) -> None:
        """配置源为空时返回 `[backup]` 设置。"""
        defaults = BackupSettings(max_retries=7, offsite_storage_enabled=True)
        loaded = await BackupConfig.load(None, defaults=defaults)

        assert loaded == BackupConfig.from_settings(defaults)
        assert loaded.max_retries == 7
        assert loaded.offsite_storage_enabled is True

    async def test_valid_values_override_defaults(self) -> None:
        """全部键合法时一次批量取数并逐项覆盖默认值。"""
        values = ConcurrentStableDict[str, str](
            {
                DEFAULT_RETENTION_DAYS_KEY: "90",
                RUN_TIMEOUT_SECONDS_KEY: "7200",
                MAX_RETRIES_KEY: "5",
                RETRY_BACKOFF_SECONDS_KEY: "60",
                FAILURE_ALERT_ENABLED_KEY: "false",
                OFFSITE_STORAGE_ENABLED_KEY: "true",
            }
        )
        source = _MapSource(values)

        loaded = await BackupConfig.load(cast("object", source))  # type: ignore[arg-type]

        assert list(source.requested) == list(BACKUP_CONFIG_KEYS)
        assert loaded.default_retention_days == 90
        assert loaded.run_timeout_seconds == 7200
        assert loaded.max_retries == 5
        assert loaded.retry_backoff_seconds == 60
        assert loaded.failure_alert_enabled is False
        assert loaded.offsite_storage_enabled is True

    async def test_missing_invalid_and_out_of_range_fall_back_per_field(self) -> None:
        """缺失 / 空串 / 非整数 / 越界 / 非法布尔分别回落对应默认字段。"""
        defaults = BackupSettings()
        values = ConcurrentStableDict[str, str](
            {
                DEFAULT_RETENTION_DAYS_KEY: "not-int",
                RUN_TIMEOUT_SECONDS_KEY: " ",
                MAX_RETRIES_KEY: "11",
                # RETRY_BACKOFF_SECONDS_KEY 缺失
                # FAILURE_ALERT_ENABLED_KEY 缺失
                OFFSITE_STORAGE_ENABLED_KEY: "not-bool",
            }
        )

        loaded = await BackupConfig.load(cast("object", _MapSource(values)), defaults=defaults)  # type: ignore[arg-type]

        assert loaded.default_retention_days == defaults.default_retention_days
        assert loaded.run_timeout_seconds == defaults.run_timeout_seconds
        assert loaded.max_retries == defaults.max_retries
        assert loaded.retry_backoff_seconds == defaults.retry_backoff_seconds
        assert loaded.failure_alert_enabled == defaults.failure_alert_enabled
        assert loaded.offsite_storage_enabled == defaults.offsite_storage_enabled

    async def test_source_exception_falls_back_to_defaults(self) -> None:
        """配置源取数抛异常时整体回落 `[backup]` 设置。"""
        defaults = BackupSettings(max_retries=2)
        loaded = await BackupConfig.load(cast("object", _BoomSource()), defaults=defaults)  # type: ignore[arg-type]

        assert loaded == BackupConfig.from_settings(defaults)


class TestMonitorBackupSeedDefaults(UnitCase):
    """平台默认种子与 `[monitor]` / `[backup]` / Settings 一致。"""

    def test_platform_config_defaults_contain_monitor_backup_keys(self) -> None:
        """`seed-config.toml` 14 个 `monitor.*` / `backup.*` 键及默认值 / 备注与配置节一致。"""
        defaults = {item.config_key: item for item in PLATFORM_CONFIG_DEFAULTS}
        settings = load_settings()
        assert len(PLATFORM_CONFIG_DEFAULTS) == 95
        assert PLATFORM_CONFIG_DEFAULTS[-1].config_key == OFFSITE_STORAGE_ENABLED_KEY
        for key, attr in _MONITOR_KEY_TO_ATTR.items():
            item = defaults.get(key)
            assert item is not None, key
            value = getattr(settings.monitor, attr)
            expected = str(value).lower() if isinstance(value, bool) else str(value)
            assert item.value == expected, key
            assert item.remark
        for key, attr in _BACKUP_KEY_TO_ATTR.items():
            item = defaults.get(key)
            assert item is not None, key
            value = getattr(settings.backup, attr)
            expected = str(value).lower() if isinstance(value, bool) else str(value)
            assert item.value == expected, key
            assert item.remark
        assert "monitor.alert.recipients" not in defaults
        assert "monitor.alert.webhook_url" not in defaults

    def test_seed_values_same_as_settings_defaults(self) -> None:
        """种子默认值与 `MonitorSettings` / `BackupSettings` 字段默认值逐项一致。"""
        defaults = {item.config_key: item.value for item in PLATFORM_CONFIG_DEFAULTS}
        monitor = MonitorSettings()
        backup = BackupSettings()
        for attr, value in _MONITOR_DEFAULTS.items():
            if attr in ("alert_recipients", "alert_webhook_url"):
                continue
            key = next(k for k, a in _MONITOR_KEY_TO_ATTR.items() if a == attr)
            expected = str(value).lower() if isinstance(value, bool) else str(value)
            assert defaults[key] == expected
            assert getattr(monitor, attr) == value
        for attr, value in _BACKUP_DEFAULTS.items():
            key = next(k for k, a in _BACKUP_KEY_TO_ATTR.items() if a == attr)
            expected = str(value).lower() if isinstance(value, bool) else str(value)
            assert defaults[key] == expected
            assert getattr(backup, attr) == value
