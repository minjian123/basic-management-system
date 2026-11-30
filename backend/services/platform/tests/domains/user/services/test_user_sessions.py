"""用户会话失效客户端（Kiwi 3112）：成功 / 下游非 200 / 异常降级 / 载荷解析。"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_platform.domains.user.services.user_sessions import (
    IDENTITY_SERVICE_KEY,
    REASON_USER_DISABLED,
    REASONS,
    REVOKE_USER_SESSIONS_PATH,
    UserSessionClient,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3112)


class _Response:
    """服务间调用响应替身（状态码 + JSON 载荷）。"""

    auto_register = False

    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: JSON 载荷。
        """
        return self._payload


class _ClientProbe:
    """服务间调用客户端替身：记录请求并回带预设响应 / 异常。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object = None, error: Exception | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self._error = error
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并回带响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 响应。

        Raises:
            Exception: 预设异常（模拟不可达 / 超时）。
        """
        self.requests.add(request)
        if self._error is not None:
            raise self._error
        return _Response(self.status_code, self._payload)


def _client(probe: _ClientProbe) -> UserSessionClient:
    """把客户端替身按契约注入。

    Args:
        probe: 客户端替身。

    Returns:
        UserSessionClient: 会话失效客户端。
    """
    return UserSessionClient(cast("BaseServiceClient", probe))


class TestUserSessionClient(PlatformUnitCase):
    """跨服务会话失效：尽力而为语义。"""

    async def test_success_reports_revoked_count(self) -> None:
        """200 且载荷含撤销数时返回成功，请求指向 identity 内部端点。"""
        probe = _ClientProbe(payload={"code": 0, "data": {"revoked": 3}})

        ok = await _client(probe).revoke_user_sessions(42, reason=REASON_USER_DISABLED)

        assert ok is True
        request = probe.requests[0]
        assert request.service == IDENTITY_SERVICE_KEY
        assert request.path == REVOKE_USER_SESSIONS_PATH
        assert request.method == "POST"
        assert dict(cast("ConcurrentStableDict[str, object]", request.json_body)) == {
            "user_id": 42,
            "reason": REASON_USER_DISABLED,
        }

    async def test_non_200_degrades_to_false(self) -> None:
        """下游非 200 不阻断主流程，返回 False。"""
        probe = _ClientProbe(status_code=500, payload={"code": 1})

        assert await _client(probe).revoke_user_sessions(1, reason=REASON_USER_DISABLED) is False

    async def test_exception_degrades_to_false(self) -> None:
        """不可达 / 超时等异常一律按失败处置。"""
        probe = _ClientProbe(error=RuntimeError("不可达"))

        assert await _client(probe).revoke_user_sessions(1, reason=REASON_USER_DISABLED) is False

    async def test_payload_without_revoked_still_succeeds(self) -> None:
        """200 但载荷缺字段 / 类型不对：仍算调用成功（撤销数按 0）。"""
        probes = (
            _ClientProbe(payload={"code": 0, "data": {}}),
            _ClientProbe(payload={"code": 0, "data": {"revoked": "3"}}),
            _ClientProbe(payload={"code": 0, "data": {"revoked": True}}),
            _ClientProbe(payload={"code": 0, "data": None}),
            _ClientProbe(payload={"code": 0}),
            _ClientProbe(payload=[]),
        )

        for probe in probes:
            assert await _client(probe).revoke_user_sessions(1, reason=REASON_USER_DISABLED) is True

    async def test_reason_catalog(self) -> None:
        """撤销原因三个取值（停用 / 删除 / 重置密码）。"""
        assert list(REASONS) == ["user_disabled", "user_deleted", "password_reset"]
