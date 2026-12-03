"""登录 / 刷新 / 改密契约：字段边界、默认值与 cookie 常量。

契约是前后端唯一约定：长度上限放宽会让超长口令打到哈希实现，默认值改错会让 `remember_me`
静默变成「会话级」。cookie 三个常量集中在契约里（名字 / 路径 / 历史路径），改一处即生效。
"""

# 负向契约：故意缺必填字段构造模型，验证一律拒收
# pyright: reportCallIssue=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_identity.domains.auth.schemas.auth import (
    REFRESH_COOKIE_LEGACY_PATHS,
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
    CaptchaInput,
    ChangePasswordRequest,
    ChangePasswordResult,
    LoginRequest,
    LoginResult,
    PlatformLoginState,
    PlatformUpdatePasswordResult,
    PlatformUserSummary,
    PlatformVerifyResult,
    RefreshResult,
    UserSummary,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3460)


class TestCookieConstants(ServiceUnitCase):
    """refresh cookie 口径。"""

    async def test_cookie_name_and_path(self) -> None:
        """cookie 名固定，路径取 `/`（外部路径前缀不匹配服务内路径）。"""
        assert REFRESH_COOKIE_NAME == "bms_refresh_token"
        assert REFRESH_COOKIE_PATH == "/"
        assert list(REFRESH_COOKIE_LEGACY_PATHS) == ["/api/v1/auth"]


class TestLoginRequest(ServiceUnitCase):
    """登录请求边界。"""

    async def test_defaults(self) -> None:
        """验证码与租户可缺省，`remember_me` 缺省 False（会话级 cookie）。"""
        request = LoginRequest(account="alice", password="secret")

        assert request.tenant is None
        assert request.captcha is None
        assert request.remember_me is False

    async def test_rejects_empty_account_and_password(self) -> None:
        """空账号 / 空口令一律拒收。"""
        with pytest.raises(ValidationError):
            LoginRequest(account="", password="secret")
        with pytest.raises(ValidationError):
            LoginRequest(account="alice", password="")

    async def test_rejects_overlong_fields(self) -> None:
        """账号上限 64、口令上限 512、租户编码上限 64。"""
        with pytest.raises(ValidationError):
            LoginRequest(account="a" * 65, password="secret")
        with pytest.raises(ValidationError):
            LoginRequest(account="alice", password="p" * 513)
        with pytest.raises(ValidationError):
            LoginRequest(account="alice", password="secret", tenant="t" * 65)

    async def test_captcha_input_defaults(self) -> None:
        """验证码字段缺省值（形态 image、空编号 / 空码、空轨迹）。"""
        captcha = CaptchaInput()

        assert captcha.kind == "image"
        assert captcha.captcha_id == ""
        assert captcha.code == ""
        assert list(captcha.trace) == []


class TestLoginResults(ServiceUnitCase):
    """登录 / 刷新 / 改密响应体。"""

    async def test_user_summary_snowflake_is_int_inside(self) -> None:
        """雪花主键内部为 int、JSON 输出字符串（超 JS 安全整数）。"""
        summary = UserSummary(id=1001, username="alice", name="爱丽丝")

        assert summary.id == 1001
        assert summary.model_dump()["id"] == "1001"
        assert '"id":"1001"' in summary.model_dump_json()

    async def test_user_summary_optional_fields_default_none(self) -> None:
        """租户 / 语言 / 时区可空，强制改密缺省 False。"""
        summary = UserSummary(id=1, username="a", name="b")

        assert summary.tenant is None
        assert summary.locale is None
        assert summary.must_change_password is False

    async def test_login_result_token_type(self) -> None:
        """登录与刷新响应的 `token_type` 缺省 Bearer。"""
        summary = UserSummary(id=1, username="a", name="b")
        login = LoginResult(access_token="t", expires_in=1800, user=summary)
        refresh = RefreshResult(access_token="t", expires_in=1800)

        assert login.token_type == "Bearer"
        assert refresh.token_type == "Bearer"

    async def test_change_password_request_and_result(self) -> None:
        """改密请求两字段必填；结果两字段必填。"""
        with pytest.raises(ValidationError):
            ChangePasswordRequest(old_password="x")
        result = ChangePasswordResult(changed=True, revoked_sessions=2)

        assert result.revoked_sessions == 2


class TestPlatformContracts(ServiceUnitCase):
    """platform 内部凭据契约的映射形态。"""

    async def test_verify_result_defaults(self) -> None:
        """全字段缺省：未命中、无效、未锁定、无用户概要。"""
        result = PlatformVerifyResult()

        assert result.found is False
        assert result.valid is False
        assert result.locked is False
        assert result.status == ""
        assert result.user is None

    async def test_update_password_result(self) -> None:
        """改密结果：缺省未更新、原因为空串、违规清单为空。"""
        result = PlatformUpdatePasswordResult()

        assert result.updated is False
        assert result.reason == ""
        assert list(result.violations) == []

    async def test_login_state_defaults(self) -> None:
        """登录态回读：失败计数 0、锁定 / 最近登录可空。"""
        state = PlatformLoginState()

        assert state.failed_count == 0
        assert state.locked_until is None
        assert state.last_login_at is None

    async def test_user_summary_requires_fields(self) -> None:
        """platform 用户概要三字段必填（缺字段会让登录响应缺用户名）。"""
        with pytest.raises(ValidationError):
            PlatformUserSummary(id=1, username="a")
