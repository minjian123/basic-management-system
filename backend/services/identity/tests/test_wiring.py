"""装配面：认证域实现的构造入口（只做再导出与无参构造，不承载业务规则）。

跨域消费方（联邦域的 SSO 回调）只能经本模块**构造**认证域实现，域实现之间仍零 import；因此这里
断言「出口是协议、构造出的是实现」与「再导出的工厂与域内同一对象」两件事。
"""

from __future__ import annotations

import pytest

from bms_identity import wiring
from bms_identity.domains.auth.ports import SessionCookiePolicy, SessionIssuerPort
from bms_identity.domains.auth.services.cookie_policy import HttpSessionCookiePolicy
from bms_identity.domains.auth.services.session_issuer import (
    SessionIssuer,
)
from bms_identity.domains.auth.services.session_issuer import (
    build_session_issuer as domain_build_session_issuer,
)
from tests_support.identity import (
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedSessionSecurity,
    ScriptedUserTokenIssuer,
)
from tests_support.service_cases import IdentityDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3443)


class TestExports(ServiceUnitCase):
    """出口面：符号齐全、与域内同源。"""

    async def test_all_matches_definitions(self) -> None:
        """`__all__` 两项与模块内实际定义一致（镜像工具与 `import *` 都靠它）。"""
        assert list(wiring.__all__) == ["build_cookie_policy", "build_session_issuer"]
        assert callable(wiring.build_cookie_policy)
        assert callable(wiring.build_session_issuer)

    async def test_session_issuer_factory_is_same_object(self) -> None:
        """会话签发构造入口与域内实现是同一对象（不做二次包装）。"""
        assert wiring.build_session_issuer is domain_build_session_issuer

    async def test_protocol_reexports(self) -> None:
        """协议再导出与 `ports` 模块同一对象（出口暴露契约而非实现）。"""
        assert wiring.SessionCookiePolicy is SessionCookiePolicy


class TestBuildCookiePolicy(ServiceUnitCase):
    """cookie 策略构造：无状态、满足协议。"""

    async def test_build_returns_http_policy(self) -> None:
        """构造出 `HttpSessionCookiePolicy`，且满足 `SessionCookiePolicy` 协议。"""
        policy = wiring.build_cookie_policy()

        assert isinstance(policy, HttpSessionCookiePolicy)
        assert callable(policy.apply_refresh)
        assert callable(policy.clear_refresh)

    async def test_build_is_stateless(self) -> None:
        """每次构造互不影响（无共享状态，可在请求级随意构造）。"""
        first = wiring.build_cookie_policy()
        second = wiring.build_cookie_policy()

        assert first is not second


class TestBuildSessionIssuer(IdentityDbCase):
    """会话签发构造：装配出的实例可直接签发。"""

    async def test_build_returns_ready_issuer(self) -> None:
        """构造结果是可用的 `SessionIssuer`（协议方法齐备，无需再做二次包装）。"""
        from bms_core.core.config import SessionSettings

        issuer = wiring.build_session_issuer(
            session=self.session,
            uow=self.uow,
            user_token_issuer=ScriptedUserTokenIssuer(),
            session_security=ScriptedSessionSecurity(session_ids=("7",)),
            session_store=RecordingSessionStore(),
            session_settings=SessionSettings(max_active=5),
            realtime_publisher=RecordingPublisher(),
        )

        assert isinstance(issuer, SessionIssuer)
        assert callable(issuer.issue)
        issuer_port: SessionIssuerPort = issuer
        assert callable(issuer_port.issue)
