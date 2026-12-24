"""开放接口配置节、平台默认参数种子与回落口径（阶段十 01_04；Kiwi 3616）。

覆盖：
- `OpenSettings` 12 字段默认值与范围边界（合法 / 越界）；
- `Settings` 读取 `[open]` 配置节；`BMS_OPEN__*` 环境变量覆盖；
- `OpenConfig.load` 合法 / 缺失 / 非整数 / 越界 / 配置源为空 / 取数异常逐项回落；
- `PLATFORM_CONFIG_DEFAULTS` 12 个 `open.*` 种子与 `[open]` / `OpenSettings` 默认值一致。
"""

from __future__ import annotations

from typing import cast

import pytest
from pydantic import ValidationError

from bms_core.config.open_config import (
    ACCESS_TOKEN_TTL_SECONDS_KEY,
    ALERT_FAILURE_RATE_PERCENT_KEY,
    ALERT_WINDOW_SECONDS_KEY,
    LOG_RETENTION_DAYS_KEY,
    LOG_THRESHOLD_DAYS_KEY,
    OPEN_CONFIG_KEYS,
    QUOTA_ALERT_THRESHOLD_PERCENT_KEY,
    RATE_LIMIT_MAX_REQUESTS_KEY,
    RATE_LIMIT_WINDOW_SECONDS_KEY,
    WEBHOOK_BACKOFF_BASE_SECONDS_KEY,
    WEBHOOK_FAIL_THRESHOLD_KEY,
    WEBHOOK_MAX_RETRIES_KEY,
    WEBHOOK_TIMEOUT_SECONDS_KEY,
    OpenConfig,
)
from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import OpenSettings, load_settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3616)

_EXPECTED: ConcurrentStableDict[str, int] = ConcurrentStableDict(
    {
        "access_token_ttl_seconds": 3600,
        "rate_limit_max_requests": 600,
        "rate_limit_window_seconds": 60,
        "quota_alert_threshold_percent": 80,
        "webhook_timeout_seconds": 5,
        "webhook_backoff_base_seconds": 2,
        "webhook_max_retries": 5,
        "webhook_fail_threshold": 10,
        "log_threshold_days": 90,
        "log_retention_days": 180,
        "alert_failure_rate_percent": 30,
        "alert_window_seconds": 60,
    }
)
"""确认的默认值（与 `[open]` / `seed-config.toml` 一致）。"""

_KEY_TO_ATTR: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        ACCESS_TOKEN_TTL_SECONDS_KEY: "access_token_ttl_seconds",
        RATE_LIMIT_MAX_REQUESTS_KEY: "rate_limit_max_requests",
        RATE_LIMIT_WINDOW_SECONDS_KEY: "rate_limit_window_seconds",
        QUOTA_ALERT_THRESHOLD_PERCENT_KEY: "quota_alert_threshold_percent",
        WEBHOOK_TIMEOUT_SECONDS_KEY: "webhook_timeout_seconds",
        WEBHOOK_BACKOFF_BASE_SECONDS_KEY: "webhook_backoff_base_seconds",
        WEBHOOK_MAX_RETRIES_KEY: "webhook_max_retries",
        WEBHOOK_FAIL_THRESHOLD_KEY: "webhook_fail_threshold",
        LOG_THRESHOLD_DAYS_KEY: "log_threshold_days",
        LOG_RETENTION_DAYS_KEY: "log_retention_days",
        ALERT_FAILURE_RATE_PERCENT_KEY: "alert_failure_rate_percent",
        ALERT_WINDOW_SECONDS_KEY: "alert_window_seconds",
    }
)

_BOUNDS: ConcurrentStableDict[str, tuple[int, int]] = ConcurrentStableDict(
    {
        "access_token_ttl_seconds": (60, 86400),
        "rate_limit_max_requests": (1, 1_000_000),
        "rate_limit_window_seconds": (1, 3600),
        "quota_alert_threshold_percent": (1, 100),
        "webhook_timeout_seconds": (1, 60),
        "webhook_backoff_base_seconds": (1, 3600),
        "webhook_max_retries": (0, 20),
        "webhook_fail_threshold": (1, 1000),
        "log_threshold_days": (1, 3650),
        "log_retention_days": (1, 3650),
        "alert_failure_rate_percent": (1, 100),
        "alert_window_seconds": (10, 3600),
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


class TestOpenSettings(UnitCase):
    """`[open]` 配置节模型：默认值、边界与环境变量覆盖。"""

    def test_defaults_match_confirmed_values(self) -> None:
        """12 个字段默认值与确认口径一致。"""
        settings = OpenSettings()

        for attr, value in _EXPECTED.items():
            assert getattr(settings, attr) == value

    def test_bounds_accept_edges_and_reject_out_of_range(self) -> None:
        """每个字段允许区间端点通过；低于下限 / 高于上限均抛校验错误。"""
        base = OpenSettings().model_dump()
        for attr, (low, high) in _BOUNDS.items():
            valid = OpenSettings.model_validate({**base, attr: low})
            assert getattr(valid, attr) == low
            valid_high = OpenSettings.model_validate({**base, attr: high})
            assert getattr(valid_high, attr) == high
            with pytest.raises(ValidationError):
                OpenSettings.model_validate({**base, attr: low - 1})
            with pytest.raises(ValidationError):
                OpenSettings.model_validate({**base, attr: high + 1})

    def test_settings_loads_open_section_and_env_override(self) -> None:
        """`Settings` 读取 `[open]` 配置节；`BMS_OPEN__*` 环境变量覆盖字段。"""
        base = load_settings()
        assert base.open.access_token_ttl_seconds == 3600
        assert base.open.log_retention_days == 180

        self.monkeypatch.setenv("BMS_OPEN__ACCESS_TOKEN_TTL_SECONDS", "1800")
        overridden = load_settings()
        assert overridden.open.access_token_ttl_seconds == 1800
        assert overridden.open.rate_limit_max_requests == 600


class TestOpenConfigLoad(UnitCase):
    """`OpenConfig.load` 读取与回落口径。"""

    def test_keys_and_order_match_settings_fields(self) -> None:
        """12 个键固定顺序，并与配置字段一一对应。"""
        assert len(OPEN_CONFIG_KEYS) == 12
        assert len(set(OPEN_CONFIG_KEYS)) == 12
        for attr in _KEY_TO_ATTR.values():
            assert attr in OpenSettings.model_fields
        assert list(_KEY_TO_ATTR) == list(OPEN_CONFIG_KEYS)

    async def test_none_source_returns_settings_values(self) -> None:
        """配置源为空时返回 `[open]` 设置（可注入默认设置）。"""
        defaults = OpenSettings(access_token_ttl_seconds=7200)
        loaded = await OpenConfig.load(None, defaults=defaults)

        assert loaded == OpenConfig.from_settings(defaults)
        assert loaded.access_token_ttl_seconds == 7200

    async def test_valid_values_override_defaults_in_one_batch(self) -> None:
        """全部键合法时一次批量取数并逐项覆盖默认值。"""
        values = ConcurrentStableDict[str, str](
            {
                ACCESS_TOKEN_TTL_SECONDS_KEY: "1800",
                RATE_LIMIT_MAX_REQUESTS_KEY: "120",
                RATE_LIMIT_WINDOW_SECONDS_KEY: "30",
                QUOTA_ALERT_THRESHOLD_PERCENT_KEY: "90",
                WEBHOOK_TIMEOUT_SECONDS_KEY: "10",
                WEBHOOK_BACKOFF_BASE_SECONDS_KEY: "5",
                WEBHOOK_MAX_RETRIES_KEY: "3",
                WEBHOOK_FAIL_THRESHOLD_KEY: "20",
                LOG_THRESHOLD_DAYS_KEY: "60",
                LOG_RETENTION_DAYS_KEY: "365",
                ALERT_FAILURE_RATE_PERCENT_KEY: "25",
                ALERT_WINDOW_SECONDS_KEY: "30",
            }
        )
        source = _MapSource(values)

        loaded = await OpenConfig.load(cast("object", source))  # type: ignore[arg-type]

        assert list(source.requested) == list(OPEN_CONFIG_KEYS)
        assert loaded.access_token_ttl_seconds == 1800
        assert loaded.rate_limit_max_requests == 120
        assert loaded.rate_limit_window_seconds == 30
        assert loaded.quota_alert_threshold_percent == 90
        assert loaded.webhook_timeout_seconds == 10
        assert loaded.webhook_backoff_base_seconds == 5
        assert loaded.webhook_max_retries == 3
        assert loaded.webhook_fail_threshold == 20
        assert loaded.log_threshold_days == 60
        assert loaded.log_retention_days == 365
        assert loaded.alert_failure_rate_percent == 25
        assert loaded.alert_window_seconds == 30

    async def test_missing_invalid_and_out_of_range_fall_back_per_field(self) -> None:
        """缺失 / 空串 / 非整数 / 越界分别回落对应默认字段，不影响其他字段。"""
        defaults = OpenSettings()
        values = ConcurrentStableDict[str, str](
            {
                ACCESS_TOKEN_TTL_SECONDS_KEY: "not-int",
                RATE_LIMIT_MAX_REQUESTS_KEY: "0",
                RATE_LIMIT_WINDOW_SECONDS_KEY: " ",
                QUOTA_ALERT_THRESHOLD_PERCENT_KEY: "90",
                # WEBHOOK_TIMEOUT_SECONDS_KEY 缺失
                WEBHOOK_BACKOFF_BASE_SECONDS_KEY: "3601",
                WEBHOOK_MAX_RETRIES_KEY: "-1",
                WEBHOOK_FAIL_THRESHOLD_KEY: "20",
                LOG_THRESHOLD_DAYS_KEY: "75",
                LOG_RETENTION_DAYS_KEY: "4000",
                ALERT_FAILURE_RATE_PERCENT_KEY: "0",
                ALERT_WINDOW_SECONDS_KEY: "120",
            }
        )

        loaded = await OpenConfig.load(cast("object", _MapSource(values)), defaults=defaults)  # type: ignore[arg-type]

        assert loaded.access_token_ttl_seconds == defaults.access_token_ttl_seconds
        assert loaded.rate_limit_max_requests == defaults.rate_limit_max_requests
        assert loaded.rate_limit_window_seconds == defaults.rate_limit_window_seconds
        assert loaded.quota_alert_threshold_percent == 90
        assert loaded.webhook_timeout_seconds == defaults.webhook_timeout_seconds
        assert loaded.webhook_backoff_base_seconds == defaults.webhook_backoff_base_seconds
        assert loaded.webhook_max_retries == defaults.webhook_max_retries
        assert loaded.webhook_fail_threshold == 20
        assert loaded.log_threshold_days == 75
        assert loaded.log_retention_days == defaults.log_retention_days
        assert loaded.alert_failure_rate_percent == defaults.alert_failure_rate_percent
        assert loaded.alert_window_seconds == 120

    async def test_source_exception_falls_back_to_defaults(self) -> None:
        """配置源取数抛异常时整体回落 `[open]` 设置。"""
        defaults = OpenSettings(webhook_max_retries=2)
        loaded = await OpenConfig.load(cast("object", _BoomSource()), defaults=defaults)  # type: ignore[arg-type]

        assert loaded == OpenConfig.from_settings(defaults)


class TestOpenSeedDefaults(UnitCase):
    """平台默认种子与 `[open]` / `OpenSettings` 一致。"""

    def test_platform_config_defaults_contain_open_keys(self) -> None:
        """`seed-config.toml` 12 个 `open.*` 键及默认值 / 备注与配置节一致。"""
        defaults = {item.config_key: item for item in PLATFORM_CONFIG_DEFAULTS}
        settings = load_settings()
        for key, attr in _KEY_TO_ATTR.items():
            item = defaults.get(key)
            assert item is not None, key
            assert item.value == str(getattr(settings.open, attr))
            assert item.remark

    def test_seed_values_same_as_open_settings_defaults(self) -> None:
        """种子默认值与 `OpenSettings` 字段默认值逐项一致。"""
        defaults = {item.config_key: item.value for item in PLATFORM_CONFIG_DEFAULTS}
        settings = OpenSettings()
        for key, attr in _KEY_TO_ATTR.items():
            assert defaults[key] == str(getattr(settings, attr))
