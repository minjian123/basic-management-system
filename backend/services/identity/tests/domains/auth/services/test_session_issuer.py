"""会话签发作构件：双 token 同会话 id + 会话落库 + 运行时标记 + 多端上限。

本地登录与 SSO 回调共用同一构件，保证两条入口签出的会话**同构**（`/auth/refresh` 与后续
`require_auth` 无缝消费）。多端上限必须在落库前作废最旧——顺序反了会把刚签的会话自己踢掉。
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

from bms_core.core.config import SessionSettings
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.services.session import SessionService
from bms_identity.domains.auth.services.session_issuer import (
    SessionIssuer,
    build_session_issuer,
    hash_refresh_token,
    truncate_field,
)
from tests_support.identity import (
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedSessionSecurity,
    ScriptedUserTokenIssuer,
    utc_now,
)
from tests_support.service_cases import IdentityDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3468)


class TestHelpers(ServiceUnitCase):
    """纯函数：哈希与截断。"""

    async def test_hash_is_sha256_hex(self) -> None:
        """哈希为小写十六进制 SHA-256，且同输入稳定。"""
        digest = hash_refresh_token("token-1")

        assert digest == hashlib.sha256(b"token-1").hexdigest()
        assert len(digest) == 64
        assert digest == hash_refresh_token("token-1")

    async def test_truncate_keeps_none(self) -> None:
        """None 原样返回（缺字段不变成空串）。"""
        assert truncate_field(None, 10) is None

    async def test_truncate_cuts_long_values(self) -> None:
        """超长值截到上限（设备 / IP 列宽有限，超长会写失败）。"""
        assert truncate_field("x" * 300, 255) == "x" * 255
        assert truncate_field("short", 255) == "short"


class TestIssue(IdentityDbCase):
    """签发：落库 + 标记 + 上限。"""

    def preset_sid(self, offset: int = 71) -> str:
        """派生本用例专属会话 id（跨用例不撞主键）。

        Args:
            offset: 偏移量。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100 + offset)

    def _issuer(
        self,
        *,
        security: ScriptedSessionSecurity | None = None,
        store: RecordingSessionStore | None = None,
        max_active: int = 5,
        token_issuer: ScriptedUserTokenIssuer | None = None,
    ) -> tuple[SessionIssuer, RecordingSessionStore, ScriptedUserTokenIssuer]:
        """构造签发作构件。

        Args:
            security: 会话安全替身（缺省固定会话 id `7001`）。
            store: 会话存储替身。
            max_active: 多端上限。
            token_issuer: 令牌签发替身。

        Returns:
            tuple[SessionIssuer, RecordingSessionStore, ScriptedUserTokenIssuer]: 构件与两个替身。
        """
        tokens = token_issuer or ScriptedUserTokenIssuer()
        store = store or RecordingSessionStore()
        security = security or ScriptedSessionSecurity(session_ids=(self.preset_sid(),))
        session_service = SessionService(
            session=self.session,
            uow=self.uow,
            security=security,
            store=store,
            publisher=RecordingPublisher(),
        )
        issuer = SessionIssuer(
            session=self.session,
            uow=self.uow,
            user_token_issuer=tokens,
            session_security=security,
            session_store=store,
            session_settings=SessionSettings(max_active=max_active),
            session_service=session_service,
        )
        return issuer, store, tokens

    async def test_issue_persists_session_and_marker(self) -> None:
        """落库一条会话（refresh 只存哈希）+ 写运行时标记，返回双 token。"""
        issuer, store, tokens = self._issuer()
        user_id = self.user_id()

        issued = await issuer.issue(
            user_id=user_id,
            tenant_id="1001",
            tenant_code="demo",
            ip="10.0.0.1",
            user_agent="pytest-agent",
            remember_me=True,
        )

        record = await SessionRepository(self.session).get_by_session_id(issued.session_id)
        assert record is not None
        assert record.user_id == user_id
        assert record.refresh_token_hash == hash_refresh_token(issued.refresh_token)
        assert record.device == "pytest-agent"
        assert record.remember_me is True
        assert store.saved[0] == issued.session_id
        assert store.saved_payloads[0]["tenant"] == "1001"
        assert tokens.specs[0].session_id == issued.session_id
        assert issued.access_token == f"access-{issued.session_id}"
        assert issued.refresh_token == f"refresh-{issued.session_id}"

    async def test_issue_truncates_device_and_ip(self) -> None:
        """设备截 255、IP 截 64（库列宽）。"""
        issuer, _, _ = self._issuer()

        issued = await issuer.issue(
            user_id=self.user_id(),
            tenant_id="1001",
            tenant_code="demo",
            ip="1" * 100,
            user_agent="u" * 400,
        )

        record = await SessionRepository(self.session).get_by_session_id(issued.session_id)
        assert record is not None
        assert record.device is not None
        assert len(record.device) == 255
        assert record.ip is not None
        assert len(record.ip) == 64

    async def test_issue_revokes_oldest_when_over_limit(self) -> None:
        """超上限时作废最旧会话（新会话保留）。"""
        user_id = self.user_id()
        old = f"{user_id}01"
        new = f"{user_id}02"
        await self.create_session(session_id=old, user_id=user_id, login_at=utc_now() - timedelta(hours=3))
        await self.create_session(session_id=new, user_id=user_id, login_at=utc_now() - timedelta(hours=1))
        issuer, _, _ = self._issuer(max_active=2)

        issued = await issuer.issue(user_id=user_id, tenant_id="1001", tenant_code="demo", ip=None, user_agent=None)

        repo = SessionRepository(self.session)
        oldest = await repo.get_by_session_id(old)
        newest = await repo.get_by_session_id(new)
        created = await repo.get_by_session_id(issued.session_id)
        assert oldest is not None
        assert newest is not None
        assert created is not None
        assert oldest.revoked_at is not None
        assert newest.revoked_at is None
        assert created.revoked_at is None

    async def test_issue_without_overflow_keeps_sessions(self) -> None:
        """未超上限时既有会话全部保留。"""
        user_id = self.user_id()
        existing = f"{user_id}03"
        await self.create_session(session_id=existing, user_id=user_id)
        issuer, _, _ = self._issuer(max_active=5)

        await issuer.issue(user_id=user_id, tenant_id="1001", tenant_code="demo", ip=None, user_agent=None)

        record = await SessionRepository(self.session).get_by_session_id(existing)
        assert record is not None
        assert record.revoked_at is None


class TestBuildSessionIssuer(IdentityDbCase):
    """请求级构造入口。"""

    async def test_build_wires_session_service(self) -> None:
        """构造结果可直接签发（内部会话管理服务已装配）。"""
        preset = str(self.user_id() * 100 + 81)
        issuer = build_session_issuer(
            session=self.session,
            uow=self.uow,
            user_token_issuer=ScriptedUserTokenIssuer(),
            session_security=ScriptedSessionSecurity(session_ids=(preset,)),
            session_store=RecordingSessionStore(),
            session_settings=SessionSettings(max_active=5),
            realtime_publisher=RecordingPublisher(),
        )

        issued = await issuer.issue(
            user_id=self.user_id(), tenant_id="1001", tenant_code="demo", ip=None, user_agent=None
        )

        assert issued.session_id == preset
