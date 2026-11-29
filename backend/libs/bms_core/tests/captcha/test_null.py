"""验证码占位实现（Kiwi 2870）。

为什么钉住：占位验证码**恒定通过**（未接真实渠道时不阻塞联调），但三形态各自的返回值口径仍要固定——短信
形态必须带脱敏目标与冷却秒数、图形形态不带冷却，前端按这些字段渲染倒计时与输入框；场景策略取平台默认表，
否则联调期前端拿不到「该场景是否强制」。
"""

from __future__ import annotations

import pytest

from bms_core.captcha.base import (
    CAPTCHA_TTL,
    NULL_CAPTCHA_PAYLOAD,
    SMS_CAPTCHA_TTL,
    SMS_COOLDOWN,
    CaptchaCredential,
    CaptchaKind,
    default_scene_policy,
)
from bms_core.captcha.null import NullCaptcha
from bms_core.core.capability import BaseNullObject
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2870)


class TestNullCaptcha(UnitCase):
    """占位验证码：不出图、不发短信、不读配置。"""

    async def test_image_challenge(self) -> None:
        """图形挑战不出图，有效期与场景照带、无冷却。"""
        challenge = await NullCaptcha().generate("login")

        assert challenge.kind is CaptchaKind.IMAGE
        assert (challenge.image, challenge.expires_in, challenge.cooldown) == (b"", CAPTCHA_TTL, 0)
        assert (challenge.payload, challenge.target) == (NULL_CAPTCHA_PAYLOAD, "")
        assert challenge.captcha_id != ""

    async def test_slider_challenge(self) -> None:
        """滑块挑战同样为空载荷（占位不合成图片）。"""
        challenge = await NullCaptcha().generate("login", kind=CaptchaKind.SLIDER)

        assert (challenge.kind, challenge.image, challenge.payload) == (
            CaptchaKind.SLIDER,
            b"",
            NULL_CAPTCHA_PAYLOAD,
        )

    async def test_sms_challenge(self) -> None:
        """短信挑战带脱敏目标、短信有效期与冷却。"""
        challenge = await NullCaptcha().send_sms("13812345678", "reset_password")

        assert challenge.kind is CaptchaKind.SMS
        assert (challenge.target, challenge.expires_in, challenge.cooldown) == (
            "138****5678",
            SMS_CAPTCHA_TTL,
            SMS_COOLDOWN,
        )
        assert challenge.scene == "reset_password"

    async def test_credential_always_passes(self) -> None:
        """凭证恒定通过（含兼容入口）。"""
        captcha = NullCaptcha()

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="c1", code="WRONG")) is True
        assert await captcha.verify("c1", "WRONG") is True

    async def test_policy_uses_platform_defaults(self) -> None:
        """场景策略取平台默认表（不读 `sys_config`）。"""
        captcha = NullCaptcha()

        assert await captcha.policy("login") == default_scene_policy("login")
        assert (await captcha.policy("unknown_scene")).scene == "unknown_scene"

    def test_is_placeholder(self) -> None:
        """标记为占位实现。"""
        captcha = NullCaptcha()

        assert isinstance(captcha, BaseNullObject)
        assert captcha.plugin_name == "null"
