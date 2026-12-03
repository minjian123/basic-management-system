"""自助找回密码契约：请求边界、恒成功响应与 platform 重置目标映射。

防枚举靠两点契约保证：① 发起结果只有 `sent` 一个字段且缺省 True（不带「是否找到账号」）；
② 重置目标里的通道 / 投递地址只在内部契约里出现，公开响应不回显。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_identity.domains.auth.schemas.password_reset import (
    PasswordForgotRequest,
    PasswordForgotResult,
    PasswordResetRequest,
    PasswordResetResult,
    PlatformResetTargetResult,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3461)


class TestForgotRequest(ServiceUnitCase):
    """发起找回请求。"""

    async def test_defaults(self) -> None:
        """验证码与租户可缺省。"""
        request = PasswordForgotRequest(identifier="alice")

        assert request.captcha is None
        assert request.tenant is None

    async def test_identifier_bounds(self) -> None:
        """标识必填且不超 255（邮箱上限）。"""
        with pytest.raises(ValidationError):
            PasswordForgotRequest(identifier="")
        with pytest.raises(ValidationError):
            PasswordForgotRequest(identifier="a" * 256)

    async def test_result_is_always_sent(self) -> None:
        """发起结果缺省 `sent=True`（成功路径恒同响应）。"""
        assert PasswordForgotResult().sent is True


class TestResetRequest(ServiceUnitCase):
    """提交重置请求。"""

    async def test_requires_token_and_password(self) -> None:
        """令牌与新口令必填且不超 512。"""
        with pytest.raises(ValidationError):
            PasswordResetRequest(token="", new_password="x")
        with pytest.raises(ValidationError):
            PasswordResetRequest(token="t" * 513, new_password="x")

    async def test_result_defaults_true(self) -> None:
        """成功响应的 `reset` 缺省 True。"""
        assert PasswordResetResult().reset is True


class TestResetTarget(ServiceUnitCase):
    """platform 重置目标映射（内部契约，不对外回显）。"""

    async def test_defaults_are_not_deliverable(self) -> None:
        """缺省：未找到、不可送达、通道与目标为空。"""
        target = PlatformResetTargetResult()

        assert target.found is False
        assert target.user_id is None
        assert target.deliverable is False
        assert target.channel == ""
        assert target.target == ""

    async def test_parses_target(self) -> None:
        """用户主键内部为 int；通道与投递目标原样保留。"""
        target = PlatformResetTargetResult.model_validate(
            {
                "found": True,
                "user_id": "1001",
                "account": "alice",
                "deliverable": True,
                "channel": "sms",
                "target": "13800000000",
            }
        )

        assert target.user_id == 1001
        assert target.channel == "sms"
        assert target.target == "13800000000"
