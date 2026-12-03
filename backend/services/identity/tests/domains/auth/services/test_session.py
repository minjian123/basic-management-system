"""会话管理服务：统一撤销原语 + 多端上限 + 列表 / 详情 / 踢出。

统一撤销原语是「登出 / 踢出 / 超限 / 改密 / 停用 / 删除」六条路径的唯一清理实现：落库 → 黑名单 →
删标记 →（可选）广播。任一运行时清理失败**不得**回滚已提交的 DB 撤销（标记 TTL 会自然失效兜底），
否则一次 Redis 抖动会让「踢不掉的会话」长期存在。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.core.exceptions import SessionExpiredError, SessionNotFoundError, SessionRevokedError
from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.auth.repositories.session import SessionRepository
from bms_identity.domains.auth.services.session import (
    REASON_KICK,
    REASON_LOGOUT,
    REASON_MAX_ACTIVE,
    REASON_TENANT_SUSPENDED,
    SessionService,
)
from tests_support.identity import RecordingPublisher, RecordingSessionStore, ScriptedSessionSecurity, utc_now
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3467)


class _Case(IdentityDbCase):
    """本文件共用的服务构造与会话 id 派生。"""

    def sid(self, offset: int) -> str:
        """派生十进制会话 id。

        Args:
            offset: 偏移量。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100 + offset)

    def _service(
        self, *, store: RecordingSessionStore | None = None, publisher: RecordingPublisher | None = None
    ) -> tuple[SessionService, RecordingSessionStore, RecordingPublisher]:
        """构造会话服务。

        Args:
            store: 会话存储替身（缺省记录型、读取占位）。
            publisher: 推送替身。

        Returns:
            tuple[SessionService, RecordingSessionStore, RecordingPublisher]: 服务与两个替身。
        """
        store = store or RecordingSessionStore()
        publisher = publisher or RecordingPublisher()
        service = SessionService(
            session=self.session,
            uow=self.uow,
            security=ScriptedSessionSecurity(),
            store=store,
            publisher=publisher,
        )
        return service, store, publisher


class TestListAndDetail(_Case):
    """读面。"""

    async def test_list_returns_items_and_total(self) -> None:
        """列表与计数同口径（只含在线会话）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(1), user_id=user_id)
        await self.create_session(session_id=self.sid(2), user_id=user_id, revoked=True)
        service, _, _ = self._service()

        items, total = await service.list_sessions(BasePageQuery(), user_id=user_id)

        assert [item.session_id for item in items] == [self.sid(1)]
        assert total == 1

    async def test_detail_returns_revoked_rows(self) -> None:
        """详情返回任意记录（含已撤销，供 revoked 状态查询）。"""
        await self.create_session(session_id=self.sid(3), user_id=self.user_id(), revoked=True)
        service, _, _ = self._service()

        record = await service.detail(self.sid(3))

        assert record.revoked_at is not None

    async def test_detail_missing_raises(self) -> None:
        """不存在 → 20011。"""
        service, _, _ = self._service()

        with pytest.raises(SessionNotFoundError) as exc:
            await service.detail(self.sid(99))

        self.assert_error(exc.value, code=20011)


class TestKick(_Case):
    """强制踢出（三态：不存在 / 已撤销 / 已过期）。"""

    async def test_kick_revokes_and_cleans(self) -> None:
        """踢出即时生效：落库 + 黑名单 + 删标记 + 广播。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(4), user_id=user_id)
        service, store, publisher = self._service()

        result = await service.kick(self.sid(4), tenant="1001", actor=1001)

        record = await SessionRepository(self.session).get_by_session_id(self.sid(4))
        assert record is not None
        assert record.revoked_at is not None
        assert result.reason == REASON_KICK
        assert store.blacklisted[0].endswith(self.sid(4))
        assert self.sid(4) in store.deleted
        assert publisher.events[0].event == "session.revoked"
        assert publisher.events[0].data["reason"] == REASON_KICK

    async def test_kick_missing_raises_not_found(self) -> None:
        """不存在 → 20011。"""
        service, _, _ = self._service()

        with pytest.raises(SessionNotFoundError):
            await service.kick(self.sid(98), tenant="1001")

    async def test_kick_revoked_raises(self) -> None:
        """已撤销 → 20013（重复踢出）。"""
        await self.create_session(session_id=self.sid(5), user_id=self.user_id(), revoked=True)
        service, store, _ = self._service()

        with pytest.raises(SessionRevokedError) as exc:
            await service.kick(self.sid(5), tenant="1001")

        self.assert_error(exc.value, code=20013)
        assert store.blacklisted == []

    async def test_kick_expired_raises_and_cleans(self) -> None:
        """已过期 → 20012，但仍做运行时清理（过期行不能留黑名单漏洞）。"""
        await self.create_session(session_id=self.sid(6), user_id=self.user_id(), expired=True)
        service, store, publisher = self._service()

        with pytest.raises(SessionExpiredError) as exc:
            await service.kick(self.sid(6), tenant="1001")

        self.assert_error(exc.value, code=20012)
        assert store.blacklisted
        assert publisher.events == []


class TestRevoke(_Case):
    """统一撤销原语（不抛、幂等）。"""

    async def test_revoke_active(self) -> None:
        """有效会话：落库撤销并在要求时广播。"""
        await self.create_session(session_id=self.sid(7), user_id=self.user_id())
        service, store, publisher = self._service()

        result = await service.revoke(self.sid(7), tenant="1001", reason=REASON_LOGOUT, broadcast=True)

        record = await SessionRepository(self.session).get_by_session_id(self.sid(7))
        assert result.found is True
        assert result.already_revoked is False
        assert record is not None
        assert record.revoked_at is not None
        assert store.deleted[0].endswith(self.sid(7))
        assert publisher.events[0].data["reason"] == REASON_LOGOUT

    async def test_revoke_logout_does_not_broadcast(self) -> None:
        """登出不广播（其它端无需感知）。"""
        await self.create_session(session_id=self.sid(8), user_id=self.user_id())
        service, _, publisher = self._service()

        await service.revoke(self.sid(8), tenant="1001", reason=REASON_LOGOUT)

        assert publisher.events == []

    async def test_revoke_missing(self) -> None:
        """不存在：`found=False`，不做运行时清理。"""
        service, store, publisher = self._service()

        result = await service.revoke(self.sid(97), tenant="1001", reason=REASON_LOGOUT)

        assert result.found is False
        assert store.blacklisted == []
        assert publisher.events == []

    async def test_revoke_already_revoked(self) -> None:
        """已撤销：`already_revoked=True`，不重复清理。"""
        await self.create_session(session_id=self.sid(9), user_id=self.user_id(), revoked=True)
        service, store, _ = self._service()

        result = await service.revoke(self.sid(9), tenant="1001", reason=REASON_LOGOUT)

        assert result.already_revoked is True
        assert store.blacklisted == []


class TestMaxActive(_Case):
    """多端上限。"""

    async def test_within_limit_returns_empty(self) -> None:
        """未超限不作废任何会话。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(11), user_id=user_id)
        service, _, publisher = self._service()

        revoked = await service.enforce_max_active(user_id, tenant="1001", max_active=5)

        assert list(revoked) == []
        assert publisher.events == []

    async def test_over_limit_revokes_oldest(self) -> None:
        """超限作废最旧，并为每条被作废会话广播。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(12), user_id=user_id, login_at=utc_now() - timedelta(hours=3))
        await self.create_session(session_id=self.sid(13), user_id=user_id, login_at=utc_now() - timedelta(hours=2))
        service, store, publisher = self._service()

        revoked = await service.enforce_max_active(user_id, tenant="1001", max_active=2)

        assert list(revoked) == [self.sid(12)]
        assert store.blacklisted
        assert publisher.events[0].data["reason"] == REASON_MAX_ACTIVE


class TestBulkRevoke(_Case):
    """按用户 / 按租户批量撤销。"""

    async def test_revoke_user_keeps_current_session(self) -> None:
        """自助改密保留本端会话，其余全部失效。"""
        user_id = self.user_id()
        keep = self.sid(14)
        other = self.sid(15)
        await self.create_session(session_id=keep, user_id=user_id, login_at=utc_now() - timedelta(hours=2))
        await self.create_session(session_id=other, user_id=user_id, login_at=utc_now() - timedelta(hours=1))
        service, store, _ = self._service()

        revoked = await service.revoke_user_sessions(
            user_id, tenant="1001", reason="password_reset", keep_session_id=keep
        )

        repo = SessionRepository(self.session)
        kept = await repo.get_by_session_id(keep)
        dropped = await repo.get_by_session_id(other)
        assert list(revoked) == [other]
        assert kept is not None
        assert dropped is not None
        assert kept.revoked_at is None
        assert dropped.revoked_at is not None
        assert store.blacklisted

    async def test_revoke_user_swallows_cleanup_failure(self) -> None:
        """运行时清理失败只告警，不影响已提交的 DB 撤销与返回清单。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(16), user_id=user_id)
        service, _, _ = self._service(store=RecordingSessionStore(fail_on="blacklist"))

        revoked = await service.revoke_user_sessions(user_id, tenant="1001", reason="password_reset")

        assert list(revoked) == [self.sid(16)]
        record = await SessionRepository(self.session).get_by_session_id(self.sid(16))
        assert record is not None
        assert record.revoked_at is not None

    async def test_revoke_tenant_covers_all_active(self) -> None:
        """租户停用：本租户库全部在线会话失效（全局操作用显式事务隔离，收尾整体回滚）。"""
        from bms_core.db.unit_of_work import DbUnitOfWork
        from tests_support.identity import create_session_row, rolled_back_session

        user_id = self.user_id()
        active_a = self.sid(17)
        active_b = self.sid(18)
        already = self.sid(19)
        async with rolled_back_session() as session:
            await create_session_row(session, session_id=active_a, user_id=user_id, commit=False)
            await create_session_row(session, session_id=active_b, user_id=user_id + 1, commit=False)
            await create_session_row(session, session_id=already, user_id=user_id, revoked_at=utc_now(), commit=False)
            # 结束当前 SAVEPOINT（外层事务仍未提交）：让服务的 `uow.begin()` 能重新开一个 savepoint
            await session.commit()
            publisher = RecordingPublisher()
            service = SessionService(
                session=session,
                uow=DbUnitOfWork(session),
                security=ScriptedSessionSecurity(),
                store=RecordingSessionStore(),
                publisher=publisher,
            )

            revoked = await service.revoke_tenant_sessions(tenant="1001", reason=REASON_TENANT_SUSPENDED)

            repo = SessionRepository(session)
            record_a = await repo.get_by_session_id(active_a)
            record_b = await repo.get_by_session_id(active_b)
            assert {active_a, active_b} <= set(revoked)
            assert already not in set(revoked)
            assert record_a is not None
            assert record_b is not None
            assert record_a.revoked_at is not None
            assert record_b.revoked_at is not None
            assert REASON_TENANT_SUSPENDED in {event.data["reason"] for event in publisher.events}

    async def test_revoke_tenant_swallows_cleanup_failure(self) -> None:
        """单会话清理异常记 warning 并继续（DB 撤销已提交，标记 TTL 兜底）。"""
        from bms_core.db.unit_of_work import DbUnitOfWork
        from tests_support.identity import create_session_row, rolled_back_session

        target = self.sid(20)
        async with rolled_back_session() as session:
            await create_session_row(session, session_id=target, user_id=self.user_id(), commit=False)
            await session.commit()
            service = SessionService(
                session=session,
                uow=DbUnitOfWork(session),
                security=ScriptedSessionSecurity(),
                store=RecordingSessionStore(fail_on="delete"),
                publisher=RecordingPublisher(),
            )

            revoked = await service.revoke_tenant_sessions(tenant="1001", reason=REASON_TENANT_SUSPENDED)

            record = await SessionRepository(session).get_by_session_id(target)
            assert target in set(revoked)
            assert record is not None
            assert record.revoked_at is not None
