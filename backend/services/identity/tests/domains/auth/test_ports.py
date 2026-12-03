"""认证域协议：跨域消费方只依赖 `ports`，实现类留在域内。

协议是「域出口」的骨架：改协议必须动本文件（评审与护栏都看得见），改实现不该影响出口面。用例断言
三件事——协议方法齐备、两个实现类同签名、实现类不出现在域出口。
"""

from __future__ import annotations

import inspect

import pytest

from bms_identity.domains.auth import public
from bms_identity.domains.auth.dto import IssuedSession
from bms_identity.domains.auth.ports import SessionCookiePolicy, SessionIssuerPort
from bms_identity.domains.auth.services.cookie_policy import HttpSessionCookiePolicy
from bms_identity.domains.auth.services.session_issuer import SessionIssuer
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3451)


class TestSessionIssuerPort(ServiceUnitCase):
    """会话签发协议。"""

    async def test_declares_issue(self) -> None:
        """只有 `issue` 一个方法，且为协程（签发要落库 + 写会话标记）。"""
        methods = [name for name in vars(SessionIssuerPort) if not name.startswith("_")]

        assert methods == ["issue"]
        assert inspect.iscoroutinefunction(SessionIssuerPort.issue)

    async def test_implementation_signature_matches(self) -> None:
        """实现类同签名（关键字参数名一致，否则跨域调用会静默走默认值）。"""
        port = inspect.signature(SessionIssuerPort.issue)
        implementation = inspect.signature(SessionIssuer.issue)

        assert list(port.parameters) == list(implementation.parameters)
        assert port.parameters["user_id"].kind is implementation.parameters["user_id"].kind

    async def test_implementation_returns_issued_session(self) -> None:
        """实现类返回注解解析后是 `IssuedSession`（域出口只交不可变 DTO）。"""
        from typing import get_type_hints

        annotation = get_type_hints(SessionIssuer.issue)["return"]

        assert annotation is IssuedSession


class TestSessionCookiePolicyPort(ServiceUnitCase):
    """refresh cookie 策略协议。"""

    async def test_declares_two_sync_methods(self) -> None:
        """下发与清理都是同步方法（只改响应对象，不碰 I/O）。"""
        methods = [name for name in SessionCookiePolicy.__dict__ if not name.startswith("_")]

        assert methods == ["apply_refresh", "clear_refresh"]
        for name in methods:
            assert not inspect.iscoroutinefunction(getattr(SessionCookiePolicy, name))

    async def test_implementation_signature_matches(self) -> None:
        """实现类同签名（参数名与应用调用点一致）。"""
        for name in ("apply_refresh", "clear_refresh"):
            port = inspect.signature(getattr(SessionCookiePolicy, name))
            implementation = inspect.signature(getattr(HttpSessionCookiePolicy, name))

            assert list(port.parameters) == list(implementation.parameters)


class TestDomainExport(ServiceUnitCase):
    """域公共出口只交协议与 DTO，不夹带实现类。"""

    async def test_exports_contracts_only(self) -> None:
        """三项出口都是契约 / DTO；两个实现类不在出口里。"""
        assert list(public.__all__) == ["IssuedSession", "SessionCookiePolicy", "SessionIssuerPort"]
        assert public.IssuedSession is IssuedSession
        assert public.SessionCookiePolicy is SessionCookiePolicy
        assert public.SessionIssuerPort is SessionIssuerPort
        assert not hasattr(public, "SessionIssuer")
        assert not hasattr(public, "HttpSessionCookiePolicy")

    async def test_no_builders_in_export(self) -> None:
        """构造入口留在装配面（`bms_identity.wiring`），出口不放工厂函数。"""
        assert not hasattr(public, "build_session_issuer")
        assert not hasattr(public, "build_cookie_policy")
