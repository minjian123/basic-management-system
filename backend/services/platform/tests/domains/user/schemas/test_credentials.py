"""凭据契约（Kiwi 3101）：请求响应默认值与长度 / 数值边界。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.user.schemas.credentials import (
    CredentialVerifyRequest,
    CredentialVerifyResult,
    LoginStateRequest,
    LoginStateResult,
    UpdatePasswordRequest,
    UpdatePasswordResult,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3101)


class TestCredentialContract(PlatformUnitCase):
    """内部凭据契约的边界。"""

    async def test_verify_request_rejects_blank_fields(self) -> None:
        """账号与口令都必须非空。"""
        request = CredentialVerifyRequest(account="u1", password="p")

        assert request.account == "u1"
        with pytest.raises(ValidationError):
            CredentialVerifyRequest(account="", password="p")
        with pytest.raises(ValidationError):
            CredentialVerifyRequest(account="u1", password="")

    async def test_verify_result_defaults(self) -> None:
        """未命中时默认不重哈希、不强制改密、无用户概要。"""
        result = CredentialVerifyResult(found=False, valid=False, locked=False, status="")

        assert result.rehashed is False
        assert result.pwd_reset_required is False
        assert result.user is None

    async def test_update_password_keep_history_bounds(self) -> None:
        """历史保留条数取值 0~50，越界即拒。"""
        assert UpdatePasswordRequest(account="u", new_password="p", keep_history=0).keep_history == 0
        assert UpdatePasswordRequest(account="u", new_password="p").keep_history is None
        with pytest.raises(ValidationError):
            UpdatePasswordRequest(account="u", new_password="p", keep_history=51)
        with pytest.raises(ValidationError):
            UpdatePasswordRequest(account="u", new_password="p", keep_history=-1)

    async def test_update_password_result_defaults(self) -> None:
        """成功时不带原因与违规清单。"""
        result = UpdatePasswordResult(updated=True)

        assert result.reason == ""
        assert not result.violations

    async def test_login_state_request_non_negative(self) -> None:
        """失败计数与锁定时长不得为负。"""
        request = LoginStateRequest(account="u", success=False, failed_count=3, lock_seconds=0)

        assert request.failed_count == 3
        with pytest.raises(ValidationError):
            LoginStateRequest(account="u", success=False, failed_count=-1)
        with pytest.raises(ValidationError):
            LoginStateRequest(account="u", success=False, lock_seconds=-1)

    async def test_login_state_result_defaults(self) -> None:
        """登录态结果：锁定到期与最近登录默认空。"""
        result = LoginStateResult(failed_count=0)

        assert result.locked_until is None
        assert result.last_login_at is None
