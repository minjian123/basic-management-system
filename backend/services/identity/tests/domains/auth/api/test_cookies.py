"""refresh cookie 下发与清理：只做薄转发，口径全在 `services/cookie_policy.py`。

三条安全属性必须逐项断言：`HttpOnly`（脚本读不到）、`SameSite=Lax`（跨站不带）、`Path=/`
（浏览器按前缀匹配回传，服务内路径与外部 `/api/{service}/v1/...` 不构成前缀关系）。清理要覆盖
历史路径，否则旧作用域 cookie 残留在浏览器里清不掉。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request, Response

from bms_core.core.concurrent import ConcurrentStableList
from bms_identity.domains.auth.api.cookies import clear_refresh_cookie, set_refresh_cookie
from bms_identity.domains.auth.schemas.auth import REFRESH_COOKIE_NAME
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3454)


def _request(*, secure: bool) -> Request:
    """构造只带 cookie 安全开关的最小请求。

    Args:
        secure: 是否要求 Secure（生产 true / dev false）。

    Returns:
        Request: 请求对象（仅用到 `app.state.settings.login.cookie_secure`）。
    """
    state = SimpleNamespace(settings=SimpleNamespace(login=SimpleNamespace(cookie_secure=secure)))
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=state)))


def _cookie_headers(response: Response) -> ConcurrentStableList[str]:
    """取响应里的全部 Set-Cookie 头原文。

    Args:
        response: 响应对象。

    Returns:
        ConcurrentStableList[str]: 头值清单。
    """
    return ConcurrentStableList(value.decode() for name, value in response.raw_headers if name.lower() == b"set-cookie")


class TestSetRefreshCookie(ServiceUnitCase):
    """下发 refresh cookie。"""

    async def test_writes_secure_cookie(self) -> None:
        """生产态带 Secure / HttpOnly / SameSite=lax / Path=/ 与 max-age。"""
        response = Response()

        set_refresh_cookie(response, _request(secure=True), "token-1", 1209600)

        header = _cookie_headers(response)[0]
        assert f"{REFRESH_COOKIE_NAME}=token-1" in header
        assert "HttpOnly" in header
        assert "Secure" in header
        assert "SameSite=lax" in header
        assert "Path=/" in header
        assert "Max-Age=1209600" in header

    async def test_session_cookie_when_max_age_missing(self) -> None:
        """`max_age=None` 下发会话 cookie（浏览器关闭即失效，无 Max-Age）。"""
        response = Response()

        set_refresh_cookie(response, _request(secure=False), "token-2", None)

        header = _cookie_headers(response)[0]
        assert "Max-Age" not in header
        assert "Secure" not in header

    async def test_last_write_wins(self) -> None:
        """重复下发时后一条生效（浏览器按同名同路径覆盖，刷新轮换靠它换新票据）。"""
        response = Response()

        set_refresh_cookie(response, _request(secure=False), "old", 60)
        set_refresh_cookie(response, _request(secure=False), "new", 60)

        headers = _cookie_headers(response)
        assert "new" in headers[-1]
        assert "old" not in headers[-1]


class TestClearRefreshCookie(ServiceUnitCase):
    """清理 refresh cookie。"""

    async def test_clears_current_and_legacy_paths(self) -> None:
        """当前路径与历史路径各下发一次删除（同键不同路径）。"""
        response = Response()

        clear_refresh_cookie(response)

        headers = _cookie_headers(response)
        assert len(headers) == 2
        assert any("Path=/" in header for header in headers)
        assert any("Path=/api/v1/auth" in header for header in headers)
        for header in headers:
            assert REFRESH_COOKIE_NAME in header
            assert "Max-Age=0" in header

    async def test_clearing_is_idempotent(self) -> None:
        """连续清理不报错（登出与失败路径都会调用）。"""
        response = Response()

        clear_refresh_cookie(response)
        clear_refresh_cookie(response)

        assert len(_cookie_headers(response)) == 4
