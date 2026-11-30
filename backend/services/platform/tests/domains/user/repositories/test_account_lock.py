"""账号锁定仓储（Kiwi 3098）：生效锁 / 未解锁记录 / 列表筛选与统计。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.models.platform.user import LOCK_TYPE_FAIL_LIMIT, LOCK_TYPE_MANUAL, SysAccountLock
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3098)

_NOW = datetime(2026, 11, 30, 12, 0, 0)
_PAST = datetime(2026, 11, 1, 0, 0, 0)
_FUTURE = datetime(2026, 12, 31, 0, 0, 0)


class TestAccountLockRepository(PlatformTenantDbCase):
    """锁定记录取数与筛选。"""

    async def _lock(
        self,
        user_id: int,
        *,
        lock_type: str = LOCK_TYPE_MANUAL,
        locked_at: datetime = _PAST,
        expire_at: datetime | None = None,
        unlock_at: datetime | None = None,
    ) -> SysAccountLock:
        """造一条锁定记录并落库。

        Args:
            user_id: 归属用户主键。
            lock_type: 锁定类型。
            locked_at: 锁定时间。
            expire_at: 到期时间。
            unlock_at: 解锁时间。

        Returns:
            SysAccountLock: 已落库记录。
        """
        lock = SysAccountLock(
            mid=user_id,
            lock_type=lock_type,
            reason="测试",
            locked_at=locked_at,
            expire_at=expire_at,
            unlock_at=unlock_at,
        )
        self.db.add(lock)
        await self.db.flush()
        return lock

    async def test_active_lock_requires_unlocked_and_unexpired(self) -> None:
        """生效锁＝未解锁且未到期；已到期 / 已解锁 / 其它用户都不命中。"""
        user = await self.create_user(suffix="lock-active")
        other = await self.create_user(suffix="lock-other")
        active = await self._lock(int(user.id), lock_type=LOCK_TYPE_FAIL_LIMIT, expire_at=_FUTURE)
        await self._lock(int(user.id), locked_at=_PAST, expire_at=_PAST)
        await self._lock(int(user.id), locked_at=_PAST, unlock_at=_PAST)
        await self._lock(int(other.id), expire_at=_FUTURE)
        repository = AccountLockRepository(self.session)

        found = await repository.get_active_by_user(int(user.id), now=_NOW)

        assert found is not None
        assert found.id == active.id
        assert await repository.get_active_by_user(int(user.id), now=datetime(2030, 1, 1)) is None

    async def test_active_lock_takes_latest(self) -> None:
        """同一用户多条生效锁取锁定时间最近的一条。"""
        user = await self.create_user(suffix="lock-latest")
        await self._lock(int(user.id), locked_at=_PAST)
        latest = await self._lock(int(user.id), locked_at=_NOW)
        repository = AccountLockRepository(self.session)

        found = await repository.get_active_by_user(int(user.id), now=_NOW)

        assert found is not None
        assert found.id == latest.id

    async def test_open_lock_filters_by_type(self) -> None:
        """未解锁记录可按锁定类型过滤。"""
        user = await self.create_user(suffix="lock-open")
        manual = await self._lock(int(user.id), lock_type=LOCK_TYPE_MANUAL)
        await self._lock(int(user.id), lock_type=LOCK_TYPE_FAIL_LIMIT, expire_at=_PAST)
        repository = AccountLockRepository(self.session)

        typed = await repository.get_open_by_user(int(user.id), lock_type=LOCK_TYPE_MANUAL)
        any_type = await repository.get_open_by_user(int(user.id))
        opened = await repository.list_open_by_user(int(user.id))

        assert typed is not None
        assert typed.id == manual.id
        assert any_type is not None
        assert [row.id for row in opened] == sorted(row.id for row in opened)
        assert len(opened) == 2

    async def test_list_filtered_by_active_flag(self) -> None:
        """`active=True` 只要生效锁，`active=False` 要已解锁或已到期。"""
        user = await self.create_user(suffix="lock-filter")
        active = await self._lock(int(user.id), expire_at=_FUTURE)
        expired = await self._lock(int(user.id), expire_at=_PAST)
        unlocked = await self._lock(int(user.id), unlock_at=_PAST)
        repository = AccountLockRepository(self.session)
        query = BasePageQuery(page=1, size=10)

        actives = await repository.list_filtered(query, user_id=int(user.id), active=True, now=_NOW)
        closed = await repository.list_filtered(query, user_id=int(user.id), active=False, now=_NOW)

        assert [row.id for row in actives] == [active.id]
        assert {row.id for row in closed} == {expired.id, unlocked.id}

    async def test_list_filtered_by_time_window_and_count(self) -> None:
        """锁定时间闭区间筛选；统计与列表同口径。"""
        user = await self.create_user(suffix="lock-window")
        inside = await self._lock(int(user.id), locked_at=_PAST)
        await self._lock(int(user.id), locked_at=datetime(2026, 6, 1, 0, 0, 0))
        repository = AccountLockRepository(self.session)

        rows = await repository.list_filtered(
            BasePageQuery(page=1, size=10),
            user_id=int(user.id),
            locked_from=datetime(2026, 10, 1),
            locked_to=_NOW,
        )
        total = await repository.count_filtered(
            user_id=int(user.id),
            locked_from=datetime(2026, 10, 1),
            locked_to=_NOW,
        )

        assert [row.id for row in rows] == [inside.id]
        assert total == 1
        # 本用例造的两条锁都未解锁、未到期，生效锁计数为 2（与列表口径一致）
        assert await repository.count_filtered(user_id=int(user.id), active=True, now=_NOW) == 2

    async def test_list_filtered_accepts_all_none_filters(self) -> None:
        """全部筛选为空时按作用域分页列示（共享库只做量与结构断言）。"""
        user = await self.create_user(suffix="lock-none")
        await self._lock(int(user.id))
        repository = AccountLockRepository(self.session)

        rows = await repository.list_filtered(BasePageQuery(page=1, size=200))
        total = await repository.count_filtered()

        assert len(rows) <= 200
        assert total >= len(rows)
