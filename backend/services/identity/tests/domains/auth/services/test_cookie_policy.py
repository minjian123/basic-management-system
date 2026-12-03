"""refresh cookie 策略实现（逻辑唯一落点）：下发取签发结果、清理覆盖历史路径。

策略把「cookie 长什么样」收成一处：登录 / 刷新 / SSO 回调都经它，改口径只改这里。过期时间取签发
结果的 `refresh_expires_in`——与令牌有效期同源，避免 cookie 比令牌活得久（静默续期失败）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request, Response

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_identity.domains.auth.dto import IssuedSession
from bms_identity.domains.auth.services.cookie_policy import (
    HttpSessionCookiePolicy,
    delete_refresh_cookie,
    write_refresh_cookie,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3465)


def _request(*, secure: bool) -> Request:
    """构造只带 cookie 安全开关的最小请求。

    Args:
        secure: 是否要求 Secure。

    Returns:
        Request: 请求对象。
    """
    state = SimpleNamespace(settings=SimpleNamespace(login=SimpleNamespace(cookie_secure=secure)))
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=state)))


def _issued(**overrides: object) -> IssuedSession:
    """造一份签发结果。

    Args:
        **overrides: 字段覆盖。

    Returns:
        IssuedSession: 签发结果。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "access_token": "a",
            "refresh_token": "r",
            "access_expires_in": 1800,
            "refresh_expires_in": 1209600,
            "session_id": "1",
        }
    )
    for key, value in overrides.items():
        values.set(key, value)
    return cast("Any", IssuedSession)(**values)


def _cookies(response: Response) -> ConcurrentStableList[str]:
    """取 Set-Cookie 头原文。

    Args:
        response: 响应对象。

    Returns:
        ConcurrentStableList[str]: 头值清单。
    """
    return ConcurrentStableList(value.decode() for name, value in response.raw_headers if name.lower() == b"set-cookie")


class TestWriteRefreshCookie(ServiceUnitCase):
    """底层写入函数。"""

    async def test_writes_token_and_max_age(self) -> None:
        """写入票据与有效期，安全属性齐全。"""
        response = Response()

        write_refresh_cookie(response, _request(secure=True), "token", 600)

        header = _cookies(response)[0]
        assert "bms_refresh_token=token" in header
        assert "Max-Age=600" in header
        assert "HttpOnly" in header
        assert "Secure" in header

    async def test_none_max_age_is_session_cookie(self) -> None:
        """`max_age=None` 不写有效期（浏览器关闭即失效）。"""
        response = Response()

        write_refresh_cookie(response, _request(secure=False), "token", None)

        assert "Max-Age" not in _cookies(response)[0]


class TestDeleteRefreshCookie(ServiceUnitCase):
    """底层清理函数。"""

    async def test_deletes_two_paths(self) -> None:
        """新路径与历史路径各清一次。"""
        response = Response()

        delete_refresh_cookie(response)

        headers = _cookies(response)
        assert len(headers) == 2
        assert {"/" in header for header in headers} == {True}
        assert any("/api/v1/auth" in header for header in headers)


class TestHttpSessionCookiePolicy(ServiceUnitCase):
    """协议实现：apply / clear。"""

    async def test_apply_uses_issued_expiry(self) -> None:
        """下发有效期取签发结果（与 refresh 令牌同源）。"""
        policy = HttpSessionCookiePolicy()
        response = Response()

        policy.apply_refresh(response, _request(secure=False), _issued(refresh_expires_in=42))

        assert "Max-Age=42" in _cookies(response)[0]

    async def test_clear_removes_both_paths(self) -> None:
        """清理覆盖当前与历史路径。"""
        policy = HttpSessionCookiePolicy()
        response = Response()

        policy.clear_refresh(response)

        assert len(_cookies(response)) == 2
