"""通知偏好缺省实现（Kiwi 2926）。

为什么钉住：缺省读取恒返回默认偏好，是「未接入偏好服务的产品仍能收到通知」的兜底。
只要它开始返回「全关」或抛错，装配了缺省实现的产品就会静默丢掉所有通知。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.notification.preference import NotificationPreference
from bms_core.notification.preference_null import NullNotificationPreferenceStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2926)


class TestNullNotificationPreferenceStore(UnitCase):
    """占位通知偏好读取：任意用户恒默认。"""

    async def test_returns_default_preference_for_any_user(self) -> None:
        """任意用户都拿到全渠道开启、无免打扰的默认偏好。"""
        store = NullNotificationPreferenceStore()

        preference = await store.load(1)

        assert isinstance(preference, NotificationPreference)
        assert dict(preference.channels) == {"inbox": True, "email": True, "sms": True}
        assert preference.dnd_enabled is False
        assert preference.timezone is None

    async def test_is_null_object(self) -> None:
        """占位实现继承缺省对象标识（装配期据此识别未接真实实现）。"""
        assert isinstance(NullNotificationPreferenceStore(), BaseNullObject)
