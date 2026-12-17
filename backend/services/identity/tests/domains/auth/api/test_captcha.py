"""验证码端点：出题 / 短信 / 校验 / 场景策略（全部免登录）。

验证码用于登录前的场景，要求登录态与语义相背，故四个端点都免鉴权；代价是必须自己守住「场景取值
白名单」——未知场景一律 10001，绝不回落成默认场景（否则限流与强制策略会按错场景判定）。
"""

# 用例直调 `_challenge_response` / `_ensure_scene` 两个纯映射助手（端点只做转发）
# pyright: reportPrivateUsage=false

from __future__ import annotations

import base64

import pytest

from bms_core.captcha.base import CaptchaChallenge, CaptchaKind
from bms_identity.domains.auth.api.captcha import _challenge_response, _ensure_scene
from tests_support.service_cases import IdentityCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3453)


class TestChallengeEndpoint(IdentityCase):
    """出题与短信（占位实现：图片空字节、短信脱敏回显）。"""

    async def test_create_challenge(self) -> None:
        """合法场景出题：返回编号 / 形态 / 场景与有效期。"""
        response = await self.http.post("/api/v1/captcha/challenges", json={"scene": "login", "kind": "image"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["scene"] == "login"
        assert data["kind"] == "image"
        assert data["expires_in"] > 0

    async def test_create_challenge_rejects_unknown_scene(self) -> None:
        """未登记场景 → 10001（不回落默认场景）。"""
        response = await self.http.post("/api/v1/captcha/challenges", json={"scene": "ghost", "kind": "image"})

        self.assert_error(response, code=10001)

    async def test_send_sms_masks_target(self) -> None:
        """短信验证码回显脱敏手机号（局部组件直调，通知渠道用记录替身避免外部短信配置依赖）。"""
        import fakeredis.aioredis

        from bms_core.captcha.default import DefaultCaptcha
        from bms_core.schemas.captcha import CaptchaSmsRequest
        from bms_identity.domains.auth.api.captcha import send_sms_code
        from tests_support.identity import RecordingNotifier

        notifier = RecordingNotifier(delivered=True)
        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        try:
            captcha = DefaultCaptcha(
                url="redis://localhost:6379/0",
                client=fake_redis,
                notifier=notifier,
            )
            response = await send_sms_code(captcha, CaptchaSmsRequest(phone="13800000000", scene="login"))
        finally:
            await fake_redis.aclose()

        data = response.data
        assert data is not None
        assert data.kind == CaptchaKind.SMS
        assert data.target == "138****0000"
        assert len(notifier.messages) == 1

    async def test_send_sms_rejects_unknown_scene(self) -> None:
        """短信同样校验场景白名单。"""
        response = await self.http.post("/api/v1/captcha/sms", json={"phone": "13800000000", "scene": "ghost"})

        self.assert_error(response, code=10001)


class TestVerifyEndpoint(IdentityCase):
    """凭证校验（占位实现恒通过）。"""

    async def test_verify_passes(self) -> None:
        """真实出题后携正确校验码校验：返回 `verified=True`。"""
        credential = await self.captcha_credential("login")
        response = await self.http.post(
            "/api/v1/captcha/verify",
            json={**credential, "scene": "login"},
        )

        assert response.json()["data"]["verified"] is True

    async def test_verify_rejects_unknown_scene(self) -> None:
        """未知场景 → 10001。"""
        response = await self.http.post(
            "/api/v1/captcha/verify",
            json={"captcha_id": "c1", "kind": "image", "code": "1", "scene": "ghost", "trace": []},
        )

        self.assert_error(response, code=10001)


class TestPolicyEndpoint(IdentityCase):
    """场景策略。"""

    async def test_policy_returns_scene_values(self) -> None:
        """返回场景策略四要素与可选渠道清单。"""
        response = await self.http.get("/api/v1/captcha/scenes/login/policy")

        data = response.json()["data"]
        assert data["scene"] == "login"
        assert data["fail_threshold"] > 0
        assert data["ttl"] > 0
        assert data["channels"]

    async def test_policy_rejects_unknown_scene(self) -> None:
        """未知场景 → 10001。"""
        response = await self.http.get("/api/v1/captcha/scenes/ghost/policy")

        self.assert_error(response, code=10001)


class TestHelpers(ServiceUnitCase):
    """纯函数：场景校验与挑战映射。"""

    async def test_ensure_scene_passes_known(self) -> None:
        """已登记场景原值返回。"""
        assert _ensure_scene("login") == "login"

    async def test_ensure_scene_rejects_unknown(self) -> None:
        """未登记场景抛参数错误。"""
        from bms_core.core.exceptions import ParamError

        with pytest.raises(ParamError):
            _ensure_scene("ghost")

    async def test_challenge_response_encodes_image(self) -> None:
        """图片字节转 base64（响应契约只交文本）。"""
        challenge = CaptchaChallenge(captcha_id="c1", image=b"\x89PNG", scene="login", kind=CaptchaKind.IMAGE)

        response = _challenge_response(challenge)

        assert response.image == base64.b64encode(b"\x89PNG").decode()
        assert response.captcha_id == "c1"
