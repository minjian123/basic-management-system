"""偏好键与值规则校验（Kiwi 2976）。

为什么钉住：偏好写入有三条入口（工作台 / 通用偏好接口 / 移动端），校验只在基座做一次：
① 域名白名单挡住 `sys_config` 类脏键（未知域一律拒绝）；
② `notify.channels` / `notify.dnd` / `dashboard.layout` 三个结构键走专门校验，
   否则「绕过工作台写坏布局」会直接生效；
③ 值必须 JSON 可序列化且 ≤64KB，超限拒绝而非截断；
④ 三个结构校验的失败原因要能区分「值非法（30022）」与「免打扰非法（30024）」。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import PreferenceDndInvalidError, PreferenceKeyInvalidError, PreferenceValueInvalidError
from bms_core.preference.rules import (
    NOTIFY_CHANNELS,
    PREFERENCE_DOMAINS,
    is_allowed_pref_key,
    validate_dashboard_layout,
    validate_notify_channels,
    validate_notify_dnd,
    validate_pref_value,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2976)


class TestAllowedDomains(UnitCase):
    """域名白名单。"""

    def test_domains_and_channels_are_pinned(self) -> None:
        """五个允许域与三个通知渠道是前端与后端的共同词典。"""
        assert list(PREFERENCE_DOMAINS) == ["ui", "list", "notify", "dashboard", "wizard"]
        assert list(NOTIFY_CHANNELS) == ["inbox", "email", "sms"]

    def test_allowed_key_passes(self) -> None:
        """格式合法且首段在白名单内即允许。"""
        assert is_allowed_pref_key("list.user_form") is True

    def test_unknown_domain_is_rejected(self) -> None:
        """格式合法但域名不在白名单：拒绝（防脏数据）。"""
        assert is_allowed_pref_key("unknown.key") is False

    def test_bad_shape_key_is_rejected(self) -> None:
        """格式非法直接拒绝。"""
        assert is_allowed_pref_key("ui") is False


class TestValidatePrefValue(UnitCase):
    """值序列化与三处结构校验的分派。"""

    def test_plain_value_is_serialized_compactly(self) -> None:
        """普通值序列化为紧凑 JSON（中文不转义）。"""
        assert validate_pref_value("ui.theme", {"mode": "深色"}) == '{"mode":"深色"}'

    def test_invalid_key_raises_key_error(self) -> None:
        """键不在允许范围：30021 / 400。"""
        with pytest.raises(PreferenceKeyInvalidError) as exc:
            validate_pref_value("unknown.key", 1)

        assert exc.value.code == 30021
        assert exc.value.http_status == 400

    def test_notify_channels_are_validated(self) -> None:
        """`notify.channels` 走渠道结构校验（合法值通过）。"""
        assert validate_pref_value("notify.channels", {"inbox": True, "email": False}) == (
            '{"inbox":true,"email":false}'
        )

    def test_bad_notify_channels_raise_value_error(self) -> None:
        """渠道结构非法：30022。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_pref_value("notify.channels", {"inbox": "yes"})

        assert exc.value.code == 30022

    def test_notify_dnd_is_validated(self) -> None:
        """`notify.dnd` 走免打扰结构校验（合法值通过）。"""
        assert validate_pref_value("notify.dnd", {"enabled": True, "start": "22:00", "end": "08:00"}) == (
            '{"enabled":true,"start":"22:00","end":"08:00"}'
        )

    def test_bad_notify_dnd_raises_dnd_error(self) -> None:
        """免打扰结构非法：30024（与普通值非法区分）。"""
        with pytest.raises(PreferenceDndInvalidError) as exc:
            validate_pref_value("notify.dnd", {"enabled": True, "start": "09:00", "end": "09:00"})

        assert exc.value.code == 30024

    def test_dashboard_layout_is_validated(self) -> None:
        """`dashboard.layout` 走工作台布局校验（空卡片合法）。"""
        assert validate_pref_value("dashboard.layout", {"cards": []}) == '{"cards":[]}'

    def test_bad_dashboard_layout_raises_value_error(self) -> None:
        """布局结构非法：30022。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_pref_value("dashboard.layout", "not-a-layout")

        assert exc.value.code == 30022

    def test_unserializable_value_is_rejected(self) -> None:
        """不可 JSON 序列化的值：30022。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_pref_value("ui.theme", object())

        assert exc.value.code == 30022

    def test_oversize_value_is_rejected(self) -> None:
        """超过 64KB 的值：30022（拒绝而非截断）。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_pref_value("ui.blob", "x" * 70000)

        assert exc.value.code == 30022


class TestValidateNotifyChannels(UnitCase):
    """渠道结构校验的三种失败。"""

    def test_non_mapping_is_rejected(self) -> None:
        """非对象：30022。"""
        with pytest.raises(PreferenceValueInvalidError):
            validate_notify_channels(["inbox"])

    def test_unknown_channel_is_rejected(self) -> None:
        """未知渠道名：30022（提示带渠道名）。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_notify_channels({"wechat": True})

        assert "wechat" in str(exc.value)

    def test_non_boolean_is_rejected(self) -> None:
        """渠道值非布尔：30022。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_notify_channels({"sms": 1})

        assert "sms" in str(exc.value)


class TestValidateNotifyDnd(UnitCase):
    """免打扰结构校验。"""

    def test_non_mapping_is_rejected(self) -> None:
        """非对象：30022。"""
        with pytest.raises(PreferenceValueInvalidError):
            validate_notify_dnd("22:00-08:00")

    def test_non_boolean_enabled_is_rejected(self) -> None:
        """`enabled` 非布尔：30022。"""
        with pytest.raises(PreferenceValueInvalidError):
            validate_notify_dnd({"enabled": "true"})

    def test_non_string_time_is_rejected(self) -> None:
        """起止时间非字符串：30022。"""
        with pytest.raises(PreferenceValueInvalidError):
            validate_notify_dnd({"enabled": True, "start": 22, "end": "08:00"})

    def test_bad_time_format_is_dnd_error(self) -> None:
        """时间格式非法：30024。"""
        with pytest.raises(PreferenceDndInvalidError):
            validate_notify_dnd({"enabled": True, "start": "9点", "end": "08:00"})

    def test_out_of_range_time_is_dnd_error(self) -> None:
        """时分越界：30024。"""
        with pytest.raises(PreferenceDndInvalidError):
            validate_notify_dnd({"enabled": True, "start": "24:00", "end": "08:00"})

    def test_same_start_end_when_enabled_is_dnd_error(self) -> None:
        """启用时起止相同：30024（等同关闭，必须显式关闭而非写零长度区间）。"""
        with pytest.raises(PreferenceDndInvalidError):
            validate_notify_dnd({"enabled": True, "start": "09:00", "end": "09:00"})

    def test_same_start_end_when_disabled_is_allowed(self) -> None:
        """未启用时起止相同允许（关闭态不校验区间）。"""
        validate_notify_dnd({"enabled": False, "start": "09:00", "end": "09:00"})

    def test_defaults_to_disabled_with_zero_interval(self) -> None:
        """缺省未启用、起止 00:00（允许）。"""
        validate_notify_dnd({})


class TestValidateDashboardLayout(UnitCase):
    """工作台布局结构校验。"""

    def test_empty_cards_is_valid(self) -> None:
        """空卡片合法。"""
        validate_dashboard_layout({"cards": []})

    def test_non_mapping_is_rejected_with_issue_reason(self) -> None:
        """非对象：30022 且提示带问题原因。"""
        with pytest.raises(PreferenceValueInvalidError) as exc:
            validate_dashboard_layout("not-a-layout")

        assert "工作台布局结构非法" in str(exc.value)
