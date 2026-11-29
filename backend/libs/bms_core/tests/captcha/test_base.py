"""验证码三形态契约与场景策略（Kiwi 2868）。

为什么钉住：验证码是登录链上的第一道闸。场景策略决定「哪些场景强制、失败几次后强制、渠道怎么降级」，
策略表写错就是某类入口可以不带验证码；存储键必须统一（三类渠道共用编号空间），否则校验永远取不到题；
强制校验与图形码兼容入口必须**都**落到同一判定上，否则前端换了入口就绕过校验。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Request

from bms_core.captcha import base as base_module
from bms_core.captcha.base import (
    CAPTCHA_DEFAULT_CHANNELS,
    CAPTCHA_FAIL_THRESHOLD,
    CAPTCHA_KEY_PREFIX,
    CAPTCHA_SCENE_CHANNELS,
    CAPTCHA_SCENE_POLICIES,
    CAPTCHA_SCENES,
    CAPTCHA_TTL,
    GLOBAL_CAPTCHA_SCOPE,
    NULL_CAPTCHA_PAYLOAD,
    SLIDER_EXACT_TOLERANCE,
    SLIDER_MIN_DURATION_MS,
    SLIDER_TOLERANCE,
    SMS_CAPTCHA_LENGTH,
    SMS_CAPTCHA_TTL,
    SMS_COOLDOWN,
    BaseCaptcha,
    CaptchaChallenge,
    CaptchaCredential,
    CaptchaKind,
    CaptchaScenePolicy,
    build_captcha_key,
    default_scene_policy,
    get_captcha,
    mask_phone,
)
from bms_core.captcha.null import NullCaptcha
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import CaptchaVerifyError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2868)


class _DenyCaptcha(BaseCaptcha):
    """恒定拒绝的验证码实现（业务契约替身，不参与插件自动登记）。"""

    auto_register = False

    async def generate(self, scene: str = "login", *, kind: CaptchaKind = CaptchaKind.IMAGE) -> CaptchaChallenge:
        """恒定返回空挑战。

        Args:
            scene: 使用场景。
            kind: 挑战类型。

        Returns:
            CaptchaChallenge: 空挑战。
        """
        return CaptchaChallenge(captcha_id="x", image=b"", scene=scene, kind=kind)

    async def send_sms(self, phone: str, scene: str = "login") -> CaptchaChallenge:
        """恒定返回空挑战。

        Args:
            phone: 目标手机号。
            scene: 使用场景。

        Returns:
            CaptchaChallenge: 空挑战。
        """
        return CaptchaChallenge(captcha_id="x", image=b"", scene=scene, kind=CaptchaKind.SMS)

    async def verify_credential(self, credential: CaptchaCredential) -> bool:
        """恒定不通过。

        Args:
            credential: 凭证。

        Returns:
            bool: False。
        """
        return False

    async def policy(self, scene: str) -> CaptchaScenePolicy:
        """返回平台默认策略。

        Args:
            scene: 使用场景。

        Returns:
            CaptchaScenePolicy: 默认策略。
        """
        return default_scene_policy(scene)


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求对象。
    """
    scope: dict[str, Any] = {  # bare-collections:allow - ASGI scope 由框架强制为内置 dict
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
        "state": ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }
    return Request(scope)


class TestConstants(UnitCase):
    """常量口径：有效期 / 冷却 / 滑块阈值 / 场景表。"""

    def test_captcha_constants(self) -> None:
        """有效期、短信位数与冷却、失败阈值。"""
        assert (CAPTCHA_TTL, SMS_CAPTCHA_TTL, SMS_COOLDOWN, SMS_CAPTCHA_LENGTH) == (300, 300, 60, 6)
        assert CAPTCHA_FAIL_THRESHOLD == 3
        assert (SLIDER_TOLERANCE, SLIDER_EXACT_TOLERANCE, SLIDER_MIN_DURATION_MS) == (10, 4, 300)
        assert (CAPTCHA_KEY_PREFIX, GLOBAL_CAPTCHA_SCOPE) == ("bms", "global")
        assert NULL_CAPTCHA_PAYLOAD == "{}"

    def test_scene_tables(self) -> None:
        """场景枚举与渠道降级顺序（图形码恒兜底）。"""
        assert list(CAPTCHA_SCENES) == ["login", "reset_password", "bind", "unbind", "register"]
        assert [policy.scene for policy in CAPTCHA_SCENE_POLICIES] == list(CAPTCHA_SCENES)
        assert list(CAPTCHA_DEFAULT_CHANNELS) == [CaptchaKind.SLIDER, CaptchaKind.IMAGE]
        assert list(CAPTCHA_SCENE_CHANNELS["login"]) == [CaptchaKind.SLIDER, CaptchaKind.IMAGE]
        assert list(CAPTCHA_SCENE_CHANNELS["register"]) == [CaptchaKind.SMS, CaptchaKind.SLIDER, CaptchaKind.IMAGE]

    def test_kind_values(self) -> None:
        """三形态取值与前端字段同源。"""
        assert [kind.value for kind in CaptchaKind] == ["image", "slider", "sms"]


class TestKeyAndMasking(UnitCase):
    """存储键与手机号脱敏。"""

    def test_build_captcha_key(self) -> None:
        """键为 `bms:global:captcha:{编号}`（三类渠道共用）。"""
        assert build_captcha_key("abc123") == "bms:global:captcha:abc123"

    def test_mask_phone(self) -> None:
        """手机号保留前 3 后 4；长度不足退化为前段 + 掩码（不回显原值）。"""
        assert mask_phone("13812345678") == "138****5678"
        assert mask_phone("12") == "1****"
        assert mask_phone("") == "****"


class TestValueObjects(UnitCase):
    """值对象缺省值：挑战 / 凭证 / 场景策略。"""

    def test_challenge_defaults(self) -> None:
        """挑战缺省有效期 300 秒、场景登录、形态图形、载荷空对象串。"""
        challenge = CaptchaChallenge(captcha_id="c1", image=b"png")

        assert (challenge.expires_in, challenge.scene, challenge.kind) == (CAPTCHA_TTL, "login", CaptchaKind.IMAGE)
        assert (challenge.payload, challenge.target, challenge.cooldown) == ("", "", 0)

    def test_credential_defaults(self) -> None:
        """凭证缺省无码、轨迹为空、场景登录。"""
        credential = CaptchaCredential(captcha_id="c1")

        assert (credential.kind, credential.code, credential.scene) == (CaptchaKind.IMAGE, "", "login")
        assert list(credential.trace) == []

    def test_scene_policy_defaults(self) -> None:
        """场景策略缺省强制、失败阈值 3、有效期 300、冷却 60、渠道为滑块 + 图形。"""
        policy = CaptchaScenePolicy(scene="login")

        assert (policy.required, policy.fail_threshold, policy.ttl, policy.cooldown) == (True, 3, 300, 60)
        assert list(policy.channels) == [CaptchaKind.SLIDER, CaptchaKind.IMAGE]


class TestDefaultScenePolicy(UnitCase):
    """默认场景策略表与未登记场景回落。"""

    def test_registered_scene(self) -> None:
        """已登记场景取表内策略并带上该场景渠道顺序。"""
        policy = default_scene_policy("login")

        assert (policy.scene, policy.required) == ("login", False)
        assert list(policy.channels) == [CaptchaKind.SLIDER, CaptchaKind.IMAGE]

    def test_all_registered_scenes(self) -> None:
        """其余场景逐条可取值（找回密码 / 绑定 / 解绑 / 注册均强制）。"""
        for scene in ("reset_password", "bind", "unbind", "register"):
            policy = default_scene_policy(scene)

            assert (policy.scene, policy.required) == (scene, True)
            assert policy.channels[0] is CaptchaKind.SMS

    def test_unregistered_scene_falls_back(self) -> None:
        """未登记场景回落通用默认（场景回显入参、渠道取默认顺序）。"""
        policy = default_scene_policy("device_verify")

        assert (policy.scene, policy.required, policy.ttl) == ("device_verify", True, CAPTCHA_TTL)
        assert list(policy.channels) == list(CAPTCHA_DEFAULT_CHANNELS)


class TestRequireCredential(UnitCase):
    """强制校验与图形码兼容入口：都落到同一判定。"""

    async def test_passes_when_verified(self) -> None:
        """判定通过时不抛错；兼容入口同步为真。"""
        captcha = NullCaptcha()
        credential = CaptchaCredential(captcha_id="c1", code="ABCD")

        assert await captcha.verify_credential(credential) is True
        await captcha.require_credential(credential)
        assert await captcha.verify("c1", "ABCD") is True

    async def test_raises_when_rejected(self) -> None:
        """判定不通过即抛验证码校验错误（20101）。"""
        captcha = _DenyCaptcha()
        credential = CaptchaCredential(captcha_id="c1", code="ABCD")

        with pytest.raises(CaptchaVerifyError) as exc:
            await captcha.require_credential(credential)

        self.assert_error(exc.value, code=20101, message="c1")
        assert await captcha.verify("c1", "ABCD") is False


class TestProvider(UnitCase):
    """提供者：取 `[captcha].provider` 并解析。"""

    def test_reads_its_own_section(self) -> None:
        """提供者读的是验证码段。"""
        settings = Settings.model_validate({"captcha": {"provider": "default"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = object()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_captcha(_request(settings)) is sentinel
        assert list(recorded) == [("captcha", "default", BaseCaptcha.contract_version)]
