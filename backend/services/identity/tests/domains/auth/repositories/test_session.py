"""会话仓储（`sys_session`）：建行 / 轮换 / 撤销 / 在线查询。

撤销刻意不用 ORM 版本化更新，而是**条件置位**（`WHERE revoked_at IS NULL` 且版本自增）：并发撤销
同一条会话时后到者影响 0 行即视为「已被他人撤销」，避免把正常并发暴露成 409。在线查询的两个判定
（未撤销 + 未过期）是「在线会话」的唯一定义，漏一个就会把已踢出的会话列出来。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.auth.repositories.session import SessionRepository
from tests_support.identity import expired_at, utc_now
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3459)


class _Case(IdentityDbCase):
    """本文件的会话 id 派生（仓储把 `session_id` 同时当主键，必须是十进制串）。"""

    def sid(self, offset: int) -> str:
        """派生十进制会话 id（同一用例内唯一）。

        Args:
            offset: 偏移量。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100 + offset)


class TestCreateAndGet(_Case):
    """建行与按会话 id 取数。"""

    async def test_create_session_writes_all_fields(self) -> None:
        """`id` 与 `session_id` 同值，设备 / IP / 记住我原样落库。"""
        repo = SessionRepository(self.session)
        now = utc_now()

        record = await repo.create_session(
            session_id=self.sid(1),
            user_id=self.user_id(),
            refresh_token_hash="hash-1",
            login_at=now,
            expires_at=now + timedelta(days=1),
            device="pytest-agent",
            ip="10.0.0.1",
            remember_me=True,
        )

        assert record.id == int(self.sid(1))
        assert record.session_id == self.sid(1)
        assert record.device == "pytest-agent"
        assert record.ip == "10.0.0.1"
        assert record.remember_me is True

    async def test_get_by_session_id(self) -> None:
        """命中返回行、未命中返回 None。"""
        await self.create_session(session_id=self.sid(2), user_id=self.user_id())
        repo = SessionRepository(self.session)

        found = await repo.get_by_session_id(self.sid(2))
        missing = await repo.get_by_session_id(self.sid(99))

        assert found is not None
        assert found.session_id == self.sid(2)
        assert missing is None


class TestRotation(_Case):
    """refresh 轮换：更新哈希（以及过期时间）。"""

    async def test_update_refresh_hash(self) -> None:
        """只换哈希，会话 id 与过期时间不变。"""
        await self.create_session(session_id=self.sid(3), user_id=self.user_id())
        repo = SessionRepository(self.session)
        before = await repo.get_by_session_id(self.sid(3))
        assert before is not None

        updated = await repo.update_refresh_hash(self.sid(3), "hash-new")

        assert updated is not None
        assert updated.refresh_token_hash == "hash-new"
        assert updated.expires_at == before.expires_at

    async def test_update_missing_returns_none(self) -> None:
        """会话不存在返回 None（不静默造行）。"""
        assert await SessionRepository(self.session).update_refresh_hash(self.sid(98), "x") is None

    async def test_rotate_moves_expiry(self) -> None:
        """轮换同时滚动过期时间（记住我选项决定保留时长）。"""
        await self.create_session(session_id=self.sid(4), user_id=self.user_id(), expires_at=expired_at(minutes=5))
        repo = SessionRepository(self.session)
        target = expired_at(minutes=60 * 24 * 14)

        rotated = await repo.rotate(self.sid(4), refresh_token_hash="hash-rot", expires_at=target)

        assert rotated is not None
        assert rotated.refresh_token_hash == "hash-rot"
        assert rotated.expires_at == target

    async def test_rotate_missing_returns_none(self) -> None:
        """会话不存在返回 None。"""
        rotated = await SessionRepository(self.session).rotate(
            self.sid(97), refresh_token_hash="x", expires_at=expired_at(minutes=10)
        )

        assert rotated is None


class TestRevoke(_Case):
    """统一撤销原语。"""

    async def test_revoke_sets_timestamp(self) -> None:
        """有效会话置 `revoked_at` 并自增版本。"""
        await self.create_session(session_id=self.sid(5), user_id=self.user_id())
        repo = SessionRepository(self.session)
        moment = utc_now()

        result = await repo.revoke(self.sid(5), revoked_at=moment)

        record = await repo.get_by_session_id(self.sid(5))
        assert result is True
        assert record is not None
        assert record.revoked_at == moment
        assert record.version >= 1

    async def test_revoke_is_idempotent(self) -> None:
        """已撤销再撤销返回 True 且不改原撤销时间（并发语义：已被他人撤销）。"""
        await self.create_session(session_id=self.sid(6), user_id=self.user_id(), revoked=True)
        repo = SessionRepository(self.session)
        before = await repo.get_by_session_id(self.sid(6))
        assert before is not None
        assert before.revoked_at is not None

        result = await repo.revoke(self.sid(6), revoked_at=utc_now())

        after = await repo.get_by_session_id(self.sid(6))
        assert result is True
        assert after is not None
        assert after.revoked_at == before.revoked_at

    async def test_revoke_missing_returns_false(self) -> None:
        """会话不存在返回 False。"""
        assert await SessionRepository(self.session).revoke(self.sid(96), revoked_at=utc_now()) is False


class TestActiveQueries(_Case):
    """在线会话：列表 / 计数 / 按用户 / 全租户。"""

    async def test_list_excludes_revoked_and_expired(self) -> None:
        """只列未撤销且未过期（两个判定缺一不可）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(11), user_id=user_id)
        await self.create_session(session_id=self.sid(12), user_id=user_id, revoked=True)
        await self.create_session(session_id=self.sid(13), user_id=user_id, expired=True)
        repo = SessionRepository(self.session)

        rows = await repo.list_active(BasePageQuery(), now=utc_now(), user_id=user_id)

        assert [row.session_id for row in rows] == [self.sid(11)]
        assert await repo.count_active(now=utc_now(), user_id=user_id) == 1

    async def test_filters_by_device_and_ip(self) -> None:
        """设备与 IP 为包含匹配（模糊筛选）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(14), user_id=user_id, device="Mozilla/5.0 Chrome", ip="10.1.2.3")
        await self.create_session(session_id=self.sid(15), user_id=user_id, device="curl/8", ip="192.168.0.9")
        repo = SessionRepository(self.session)

        by_device = await repo.list_active(BasePageQuery(), now=utc_now(), user_id=user_id, device="Chrome")
        by_ip = await repo.list_active(BasePageQuery(), now=utc_now(), user_id=user_id, ip="10.1.")

        assert [row.session_id for row in by_device] == [self.sid(14)]
        assert [row.session_id for row in by_ip] == [self.sid(14)]

    async def test_filters_by_login_window(self) -> None:
        """登录时间闭区间筛选（两端都含）。"""
        user_id = self.user_id()
        start = utc_now() - timedelta(hours=3)
        await self.create_session(session_id=self.sid(16), user_id=user_id, login_at=start)
        await self.create_session(session_id=self.sid(17), user_id=user_id, login_at=utc_now())
        repo = SessionRepository(self.session)

        rows = await repo.list_active(BasePageQuery(), now=utc_now(), login_from=start, login_to=start)

        assert [row.session_id for row in rows] == [self.sid(16)]

    async def test_sortable_and_paged(self) -> None:
        """按 `login_at` 倒序 + 分页（排序字段走白名单）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(18), user_id=user_id, login_at=utc_now() - timedelta(hours=2))
        await self.create_session(session_id=self.sid(19), user_id=user_id, login_at=utc_now() - timedelta(hours=1))
        repo = SessionRepository(self.session)
        query = BasePageQuery.model_validate({"page": 1, "size": 1, "order_by": "login_at", "order": ["desc"]})

        rows = await repo.list_active(query, now=utc_now(), user_id=user_id)

        assert [row.session_id for row in rows] == [self.sid(19)]

    async def test_list_active_by_user_orders_oldest_first(self) -> None:
        """按用户取在线会话按登录时间升序（多端上限作废最旧用）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(21), user_id=user_id, login_at=utc_now() - timedelta(hours=2))
        await self.create_session(session_id=self.sid(22), user_id=user_id, login_at=utc_now() - timedelta(hours=1))
        repo = SessionRepository(self.session)

        rows = await repo.list_active_by_user(user_id, now=utc_now())

        assert [row.session_id for row in rows] == [self.sid(21), self.sid(22)]
        assert await repo.list_active_by_user(user_id + 1, now=utc_now()) == []

    async def test_list_active_all_covers_other_users(self) -> None:
        """全租户在线会话含他人行（按租户批量吊销用），但仍排除撤销 / 过期。"""
        await self.create_session(session_id=self.sid(23), user_id=self.user_id())
        await self.create_session(session_id=self.sid(24), user_id=self.user_id() + 1, revoked=True)
        repo = SessionRepository(self.session)

        rows = await repo.list_active_all(now=utc_now())

        ids = {row.session_id for row in rows}
        assert self.sid(23) in ids
        assert self.sid(24) not in ids

    async def test_count_matches_list(self) -> None:
        """计数与列表同筛选口径。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(25), user_id=user_id, device="same-device")
        await self.create_session(session_id=self.sid(26), user_id=user_id, device="same-device", revoked=True)
        repo = SessionRepository(self.session)

        rows = await repo.list_active(BasePageQuery(), now=utc_now(), user_id=user_id, device="same-device")
        total = await repo.count_active(now=utc_now(), user_id=user_id, device="same-device")

        assert len(rows) == total == 1
