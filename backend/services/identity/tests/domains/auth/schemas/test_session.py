"""会话管理契约：列表行 / 踢出结果 / 内部撤销请求与结果。

会话行是「已撤销也要能查到」的读面（`revoked_at` 非空即已撤销），因此 `revoked_at` 必须可空；
内部撤销请求的 `reason` 长度上限 32 与库列一致，放宽会让写入在库层截断或报错。
"""

# 负向契约：故意缺必填字段构造模型，验证一律拒收
# pyright: reportCallIssue=false

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_identity.domains.auth.schemas.session import (
    SESSION_REVOKED_EVENT,
    KickResult,
    RevokeTenantSessionsRequest,
    RevokeTenantSessionsResult,
    RevokeUserSessionsRequest,
    RevokeUserSessionsResult,
    SessionItem,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3462)

_NOW = datetime.now(UTC).replace(tzinfo=None)


class TestSessionItem(ServiceUnitCase):
    """会话行契约。"""

    async def test_optional_fields(self) -> None:
        """设备 / IP / 撤销时间可空，用户主键内部为 int。"""
        item = SessionItem(session_id="1", user_id=1001, login_at=_NOW, expires_at=_NOW)

        assert item.user_id == 1001
        assert item.device is None
        assert item.ip is None
        assert item.revoked_at is None

    async def test_requires_times(self) -> None:
        """登录时间与过期时间必填（排序与在线判定都依赖它们）。"""
        with pytest.raises(ValidationError):
            SessionItem(session_id="1", user_id=1, login_at=_NOW)


class TestKickResult(ServiceUnitCase):
    """踢出结果。"""

    async def test_default_reason(self) -> None:
        """原因缺省 `kick`。"""
        result = KickResult(session_id="1", revoked_at=_NOW)

        assert result.reason == "kick"

    async def test_event_name(self) -> None:
        """广播事件名与实时推送能力域一致。"""
        assert SESSION_REVOKED_EVENT == "session.revoked"


class TestInternalRequests(ServiceUnitCase):
    """服务间撤销请求 / 结果。"""

    async def test_revoke_user_request(self) -> None:
        """用户主键必填、原因长度 1~32。"""
        request = RevokeUserSessionsRequest(user_id=1001, reason="user_disabled")

        assert request.user_id == 1001
        with pytest.raises(ValidationError):
            RevokeUserSessionsRequest(user_id=1001, reason="")
        with pytest.raises(ValidationError):
            RevokeUserSessionsRequest(user_id=1001, reason="r" * 33)

    async def test_revoke_tenant_request(self) -> None:
        """目标租户编码必填且不超 64。"""
        assert RevokeTenantSessionsRequest(tenant_code="demo").tenant_code == "demo"
        with pytest.raises(ValidationError):
            RevokeTenantSessionsRequest(tenant_code="")

    async def test_results_require_count(self) -> None:
        """两条结果都必带被撤销数（0 也要明确给出）。"""
        assert RevokeUserSessionsResult(revoked=0).revoked == 0
        assert RevokeTenantSessionsResult(revoked=3).revoked == 3
        with pytest.raises(ValidationError):
            RevokeUserSessionsResult()
