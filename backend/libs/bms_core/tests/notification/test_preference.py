"""通知偏好值与读取契约（Kiwi 2924）。

为什么钉住：偏好是**降级也要通知**的最后一环——读不到时必须回落「全渠道开启、无免打扰」，
不能让通知因偏好抖动而不落库；免打扰只影响实时推送，站内信仍要落库。
时段判定还要处理三类容易出错的口径：跨零点区间（22:00–06:00）、同起止视为关闭、时区非法回落 UTC。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.notification import preference as preference_module
from bms_core.notification.preference import (
    DND_DISABLED,
    NOTIFY_PREF_CHANNELS,
    NOTIFY_PREF_DND,
    BaseNotificationPreferenceStore,
    NotificationPreference,
    default_notification_preference,
    get_notification_preference_store,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2924)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


class TestDefaults(UnitCase):
    """缺省偏好：全渠道开启、无免打扰。"""

    def test_preference_keys_are_stable(self) -> None:
        """两个偏好键是跨服务契约（发给 platform 的批量取数按此键）。"""
        assert NOTIFY_PREF_CHANNELS == "notify.channels"
        assert NOTIFY_PREF_DND == "notify.dnd"
        assert DND_DISABLED == "00:00"

    def test_default_enables_every_channel(self) -> None:
        """缺省三渠道全开、免打扰关闭、时区留空（取系统兜底）。"""
        preference = default_notification_preference()

        assert dict(preference.channels) == {"inbox": True, "email": True, "sms": True}
        assert preference.dnd_enabled is False
        assert (preference.dnd_start, preference.dnd_end) == (DND_DISABLED, DND_DISABLED)
        assert preference.timezone is None

    def test_channel_enabled_defaults_to_true_for_unknown_key(self) -> None:
        """缺键按开启处理（老偏好没有新渠道键时不能静默关掉通知）。"""
        preference = NotificationPreference()

        assert preference.channel_enabled("inbox") is True
        assert preference.channel_enabled("webhook") is True

        disabled = NotificationPreference(channels=ConcurrentStableFrozenDict({"inbox": False}))

        assert disabled.channel_enabled("inbox") is False
        assert disabled.channel_enabled("email") is True


class TestQuietHours(UnitCase):
    """免打扰时段：UTC 时刻换到判定时区后比较。"""

    def test_disabled_never_hits(self) -> None:
        """未启用免打扰，任何时刻都不命中。"""
        preference = NotificationPreference(dnd_enabled=False, dnd_start="22:00", dnd_end="06:00")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 23, 0)) is False

    def test_illegal_time_text_never_hits(self) -> None:
        """起止格式非法即视为未配置（不因配置写错而丢推送）。"""
        preference = NotificationPreference(dnd_enabled=True, dnd_start="晚上十点", dnd_end="06:00")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 23, 0)) is False

    def test_missing_time_text_never_hits(self) -> None:
        """起止缺失（None）走同一降级分支。"""
        preference = NotificationPreference(dnd_enabled=True, dnd_start=cast("str", None), dnd_end="06:00")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 23, 0)) is False

    def test_same_start_and_end_never_hits(self) -> None:
        """同起止视为关闭（否则会把「00:00–00:00」解释成全天免打扰）。"""
        preference = NotificationPreference(dnd_enabled=True, dnd_start="22:00", dnd_end="22:00")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 22, 0)) is False

    def test_same_day_window(self) -> None:
        """同日区间：区间内命中、区间外不命中。"""
        preference = NotificationPreference(dnd_enabled=True, dnd_start="09:00", dnd_end="17:00", timezone="UTC")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 12, 0)) is True
        assert preference.in_quiet_hours(datetime(2026, 1, 15, 18, 0)) is False

    def test_cross_midnight_window(self) -> None:
        """跨零点区间：晚段与早段都命中，中间段不命中。"""
        preference = NotificationPreference(dnd_enabled=True, dnd_start="22:00", dnd_end="06:00", timezone="UTC")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 23, 0)) is True
        assert preference.in_quiet_hours(datetime(2026, 1, 15, 3, 0)) is True
        assert preference.in_quiet_hours(datetime(2026, 1, 15, 12, 0)) is False

    def test_illegal_timezone_falls_back_to_utc(self) -> None:
        """时区非法时按 UTC 比较（不抛错、不丢推送）。"""
        preference = NotificationPreference(
            dnd_enabled=True, dnd_start="09:00", dnd_end="17:00", timezone="Mars/Olympus"
        )

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 12, 0)) is True
        assert preference.in_quiet_hours(datetime(2026, 1, 15, 20, 0)) is False

    def test_missing_timezone_uses_configured_default(self) -> None:
        """未指定时区取 `[i18n].default_timezone`（配置值参与判定）。"""
        self.monkeypatch.setattr(
            preference_module,
            "get_settings",
            lambda: Settings.model_validate({"i18n": {"default_timezone": "UTC"}}),
        )
        preference = NotificationPreference(dnd_enabled=True, dnd_start="09:00", dnd_end="17:00")

        assert preference.in_quiet_hours(datetime(2026, 1, 15, 12, 0)) is True


class TestContractAndProvider(UnitCase):
    """读取契约与依赖注入提供者。"""

    def test_store_contract_is_abstract(self) -> None:
        """未实现 `load` 前不得实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseNotificationPreferenceStore)()

    def test_store_declares_plugin_identity(self) -> None:
        """能力域键与插件键一致。"""
        assert BaseNotificationPreferenceStore.key == "notification_preference"
        assert BaseNotificationPreferenceStore.plugin_key == "notification_preference"

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(preference_module, "resolve_plugin", _resolve)

        resolved = get_notification_preference_store(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [
            (
                "notification_preference",
                settings.notification_preference.provider,
                BaseNotificationPreferenceStore.contract_version,
            )
        ]
