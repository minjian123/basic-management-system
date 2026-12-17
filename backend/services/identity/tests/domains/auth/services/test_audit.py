"""登录审计：失败原因映射与发件箱留痕。

失败原因是最常用的排障维度（「为什么他被锁定 / 是不是后端挂了」），映射错一格就会把「后端不可用」
记成「密码错误」。审计写入本身**不得影响登录结果**——写失败只告警（`record` 返回 False）。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import (
    AccountDisabledError,
    AccountLockedError,
    AuthError,
    CaptchaVerifyError,
    LoginFailedError,
    RateLimitError,
    ServiceUnavailableError,
)
from bms_identity.domains.auth.services.audit import (
    FAIL_REASON_ACCOUNT_DISABLED,
    FAIL_REASON_ACCOUNT_LOCKED,
    FAIL_REASON_BACKEND_UNAVAILABLE,
    FAIL_REASON_BAD_CREDENTIALS,
    FAIL_REASON_CAPTCHA_INVALID,
    FAIL_REASON_INTERNAL,
    FAIL_REASON_RATE_LIMITED,
    STATUS_FAILED,
    STATUS_SUCCESS,
    LoginAuditRecorder,
    classify_login_error,
)
from tests_support.service_cases import IdentityCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3463)


class TestClassifyError(ServiceUnitCase):
    """异常 → 失败原因（六个已知类型 + 兜底）。"""

    async def test_known_mappings(self) -> None:
        """六类认证异常各映射到固定原因码。"""
        cases = (
            (RateLimitError("x"), FAIL_REASON_RATE_LIMITED),
            (CaptchaVerifyError("x"), FAIL_REASON_CAPTCHA_INVALID),
            (AccountLockedError(), FAIL_REASON_ACCOUNT_LOCKED),
            (AccountDisabledError(), FAIL_REASON_ACCOUNT_DISABLED),
            (LoginFailedError(), FAIL_REASON_BAD_CREDENTIALS),
            (ServiceUnavailableError("x"), FAIL_REASON_BACKEND_UNAVAILABLE),
        )

        for exc, expected in cases:
            assert classify_login_error(exc) == expected

    async def test_unknown_falls_to_internal(self) -> None:
        """未登记异常（含其它认证错误）一律记 `internal_error`，不猜成密码错误。"""
        assert classify_login_error(AuthError("x")) == FAIL_REASON_INTERNAL
        assert classify_login_error(RuntimeError("boom")) == FAIL_REASON_INTERNAL

    async def test_status_constants(self) -> None:
        """状态取值固定（审计检索按这两值过滤）。"""
        assert STATUS_SUCCESS == "success"
        assert STATUS_FAILED == "failed"


class TestRecorder(IdentityCase):
    """审计记录器：写发件箱，失败不抛。"""

    async def test_record_success(self) -> None:
        """成功登录留痕返回 True（含 ip / ua / 链路 id）。"""
        from tests_support.identity import app_scope

        with app_scope(self.app):
            recorder = LoginAuditRecorder(
                registry=self.app.state.engine_registry,
                session_factory=self.app.state.session_factory,
                settings=self.app.state.settings,
            )

            result = await recorder.record(
                username=self.ns.code("audit"),
                tenant_id="1001",
                user_id=1001,
                ip="127.0.0.1",
                user_agent="pytest",
                status=STATUS_SUCCESS,
                trace_id="trace-1",
            )

        assert result is True

    async def test_record_failure_with_reason(self) -> None:
        """失败登录留痕同样成功（原因随事件落库，供失败统计）。"""
        from tests_support.identity import app_scope

        with app_scope(self.app):
            recorder = LoginAuditRecorder(
                registry=self.app.state.engine_registry,
                session_factory=self.app.state.session_factory,
                settings=self.app.state.settings,
            )

            result = await recorder.record(
                username=self.ns.code("audit-fail"),
                tenant_id=None,
                user_id=None,
                ip=None,
                user_agent=None,
                status=STATUS_FAILED,
                fail_reason=FAIL_REASON_BAD_CREDENTIALS,
            )

        assert result is True
