"""内置事务性短信模板：验证码 / 密码重置两条不可变清单与查找口径。

云短信只允许厂商已审核模板：本清单只提供**本地文案 + 参数顺序 + 厂商模板 ID 的配置键**，
真实发送的模板 ID 来自 `[sms.<渠道>]`，故这里逐条锁定参数顺序（顺序错即内容错位）。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_notification.domains.notification.sms_constants import (
    SMS_SCENE_CODE,
    SMS_TEMPLATE_CODE_CAPTCHA,
    SMS_TEMPLATE_CODE_PASSWORD_RESET,
)
from bms_notification.domains.notification.sms_defaults import (
    BUILTIN_SMS_TEMPLATES,
    PROVIDER_CAPTCHA_TEMPLATE_KEY,
    PROVIDER_PASSWORD_RESET_TEMPLATE_KEY,
    SmsTemplateDefault,
    find_builtin_sms_template,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3409)


class TestBuiltinCatalog(ServiceUnitCase):
    """内置清单的结构与参数顺序。"""

    def test_two_transactional_templates(self) -> None:
        """内置两条：验证码 / 密码重置，插入序固定。"""
        assert list(BUILTIN_SMS_TEMPLATES) == [SMS_TEMPLATE_CODE_CAPTCHA, SMS_TEMPLATE_CODE_PASSWORD_RESET]

    def test_captcha_param_order(self) -> None:
        """验证码模板参数顺序为 `code` → `minutes`（腾讯按数组顺序下发）。"""
        captcha = BUILTIN_SMS_TEMPLATES[SMS_TEMPLATE_CODE_CAPTCHA]

        assert list(captcha.provider_param_keys) == ["code", "minutes"]
        assert "{{ code }}" in captcha.content
        assert captcha.scene == SMS_SCENE_CODE
        assert captcha.provider_config_key == PROVIDER_CAPTCHA_TEMPLATE_KEY == "captcha_template_id"

    def test_password_reset_param_order(self) -> None:
        """密码重置模板参数顺序为账号 → 分钟 → 令牌 → 链接，缺参回空串。"""
        reset = BUILTIN_SMS_TEMPLATES[SMS_TEMPLATE_CODE_PASSWORD_RESET]

        assert list(reset.provider_param_keys) == ["account", "minutes", "token", "link"]
        assert "{{ link or token }}" in reset.content
        assert reset.provider_config_key == PROVIDER_PASSWORD_RESET_TEMPLATE_KEY == "password_reset_template_id"

    def test_entries_are_immutable(self) -> None:
        """条目不可变，参数顺序清单冻结（改动只能发版）。"""
        entry = BUILTIN_SMS_TEMPLATES[SMS_TEMPLATE_CODE_CAPTCHA]

        with pytest.raises(dataclasses.FrozenInstanceError):
            entry.name = "改名"  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            entry.provider_param_keys.append("extra")  # pyright: ignore[reportAttributeAccessIssue]


class TestLookup(ServiceUnitCase):
    """按 code 查找。"""

    def test_hit_returns_entry(self) -> None:
        """命中返回同一条目（同一对象）。"""
        found = find_builtin_sms_template(SMS_TEMPLATE_CODE_PASSWORD_RESET)

        assert found is BUILTIN_SMS_TEMPLATES[SMS_TEMPLATE_CODE_PASSWORD_RESET]
        assert isinstance(found, SmsTemplateDefault)

    def test_miss_returns_none(self) -> None:
        """未登记 code 返回 None（调用方据此抛 70304）。"""
        assert find_builtin_sms_template("not_registered") is None
