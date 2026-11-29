"""验证码路由契约（Kiwi 2693）：出题 / 短信 / 校验三请求与挑战 / 校验 / 策略三响应的字段与默认值。

为什么钉住：验证码是登录链路上唯一「用户可反复触发」的入口，契约字段错一格就两处同时坏——
请求侧 `kind` 缺省错会让前端以为出的是图形码而实际下发滑块；响应侧 `image` 不是 base64 字符串，
前端拿到的图片直接白屏。轨迹字段还要求「元素是三元组」，形态放宽等于把非法轨迹放进实现侧校验。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.captcha.base import CaptchaKind
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.captcha import (
    CaptchaChallengeRequest,
    CaptchaChallengeResponse,
    CaptchaPolicyResponse,
    CaptchaSmsRequest,
    CaptchaVerifyRequest,
    CaptchaVerifyResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2693)


class TestRequests(UnitCase):
    """三个请求契约：缺省值、必填项与轨迹形态。"""

    async def test_challenge_request_defaults(self) -> None:
        """出题请求缺省登录场景 + 图形码（前端不传时按最保守形态）。"""
        request = CaptchaChallengeRequest()

        assert request.scene == "login"
        assert request.kind is CaptchaKind.IMAGE

    async def test_sms_request_requires_phone(self) -> None:
        """短信请求手机号必填非空（空串会让下发链路拿到无效目标）。"""
        assert CaptchaSmsRequest(phone="13800000000").scene == "login"
        with pytest.raises(ValidationError):
            CaptchaSmsRequest(phone="")

    async def test_verify_request_defaults(self) -> None:
        """校验请求缺省图形码、校验码空串、轨迹为空集合（短信与图形不带轨迹）。"""
        request = CaptchaVerifyRequest(captcha_id="c1")

        assert request.kind is CaptchaKind.IMAGE
        assert request.code == ""
        assert isinstance(request.trace, ConcurrentStableList)
        assert len(request.trace) == 0

    async def test_verify_request_accepts_trace_points(self) -> None:
        """滑块轨迹为 `(x, y, 毫秒)` 三元组序列，按契约集合校验。"""
        request = CaptchaVerifyRequest(captcha_id="c1", kind=CaptchaKind.SLIDER, trace=[(1, 2, 30), (3, 4, 60)])

        assert list(request.trace) == [(1, 2, 30), (3, 4, 60)]

    async def test_trace_point_arity_is_enforced(self) -> None:
        """轨迹点必须是三元组（元素多一个或少一个都会让实现侧按下标取值时错位）。"""
        with pytest.raises(ValidationError):
            CaptchaVerifyRequest(captcha_id="c1", trace=[(1, 2)])

    async def test_verify_request_requires_captcha_id(self) -> None:
        """挑战编号必填（没有编号无从确认是哪一次挑战）。"""
        with pytest.raises(ValidationError):
            CaptchaVerifyRequest.model_validate({})


class TestResponses(UnitCase):
    """三个响应契约：字段齐全、渠道集合与 JSON 形态。"""

    async def test_challenge_response_fields(self) -> None:
        """挑战响应八个字段全部必填（缺一个前端就渲染不出验证码）。"""
        response = CaptchaChallengeResponse(
            captcha_id="c1",
            kind=CaptchaKind.IMAGE,
            image="",
            expires_in=300,
            scene="login",
            payload="{}",
            target="",
            cooldown=60,
        )

        assert response.cooldown == 60
        assert '"captcha_id":"c1"' in response.model_dump_json()

    async def test_verify_response_reports_verified(self) -> None:
        """校验响应只回「是否通过」（失败以业务错误码表达，不落本契约）。"""
        assert CaptchaVerifyResponse(verified=True).verified is True

    async def test_policy_response_channels_are_collection(self) -> None:
        """场景渠道落插入序集合类，JSON 输出数组（末位恒为图形码兜底）。"""
        response = CaptchaPolicyResponse(
            scene="login",
            required=True,
            fail_threshold=3,
            ttl=300,
            cooldown=60,
            channels=[CaptchaKind.SLIDER, CaptchaKind.IMAGE],
        )

        assert isinstance(response.channels, ConcurrentStableList)
        assert response.model_dump_json().endswith('"channels":["slider","image"]}')
