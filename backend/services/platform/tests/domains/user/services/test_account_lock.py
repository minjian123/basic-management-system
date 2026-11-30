"""账号锁定服务（Kiwi 3110）：不活跃扫描幂等 / 手动锁定 / 解锁 / 列表与详情。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import AccountLockNotFoundError, NotFoundError
from bms_core.models.platform.user import (
    LOCK_TYPE_INACTIVE,
    LOCK_TYPE_MANUAL,
    UNLOCK_MODE_MANUAL,
    SysAccountLock,
)
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.account_lock import (
    INACTIVE_LOCK_REASON,
    INACTIVE_LOCK_SENTINEL,
    MANUAL_LOCK_REASON,
    MANUAL_LOCK_SENTINEL,
    AccountLockService,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3110)

_NOW = datetime(2026, 11, 30, 12, 0, 0)
_ABSENT_ID = 9_000_000_000_000_000_001


class _ConfigProbe(BaseConfigSource):
    """系统参数取数替身：固定返回 `account.inactive_lock_days`。"""

    auto_register = False

    def __init__(self, value: str) -> None:
        self._value = value

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键回带固定值。

        Args:
            keys: 参数键序列。

        Returns:
            ConcurrentStableDict[str, str]: 键值表。
        """
        del keys
        return ConcurrentStableDict({"account.inactive_lock_days": self._value})


class TestInactiveScan(PlatformTenantDbCase):
    """长期未登录扫描：命中即锁定、幂等、参数回落。"""

    def _service(self, days: str) -> AccountLockService:
        """构造账号锁定服务。

        Args:
            days: 不活跃天数参数值。

        Returns:
            AccountLockService: 服务实例。
        """
        return AccountLockService(
            UserRepository(self.session),
            AccountLockRepository(self.session),
            self.uow,
            _ConfigProbe(days),
        )

    async def test_locks_stale_user_and_is_idempotent(self) -> None:
        """命中阈值的用户被锁定并落 `inactive` 锁；再扫不重复锁定。"""
        user = await self.create_user(suffix="inactive-scan")
        user.last_login_at = _NOW - timedelta(days=100)
        await self.db.commit()
        service = self._service("30")
        scope = ConcurrentStableList((int(user.id),))

        first = await service.scan_inactive(now=_NOW, user_ids=scope)
        second = await service.scan_inactive(now=_NOW, user_ids=scope)

        assert first.scanned == 1
        assert first.locked == 1
        assert second.locked == 0
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.locked_until == INACTIVE_LOCK_SENTINEL
        locks = await AccountLockRepository(self.session).list_open_by_user(int(user.id))
        assert [row.lock_type for row in locks] == [LOCK_TYPE_INACTIVE]
        assert locks[0].reason == INACTIVE_LOCK_REASON

    async def test_scan_skips_user_with_active_lock(self) -> None:
        """已有生效锁的候选跳过（不重复落锁，`locked` 不增）。"""
        user = await self.create_user(suffix="inactive-haslock")
        user.last_login_at = _NOW - timedelta(days=100)
        existing = SysAccountLock(
            mid=int(user.id), lock_type=LOCK_TYPE_MANUAL, reason="既有", locked_at=_NOW - timedelta(days=1)
        )
        self.db.add(existing)
        await self.db.commit()

        result = await self._service("30").scan_inactive(now=_NOW, user_ids=ConcurrentStableList((int(user.id),)))

        assert result.scanned == 1
        assert result.locked == 0

    async def test_full_scope_with_huge_threshold_locks_nothing(self) -> None:
        """不限定范围时按全表扫描（阈值极早 → 无候选，不误改他人数据）。"""
        await self.create_user(suffix="inactive-full")

        result = await self._service("100000").scan_inactive(now=_NOW)

        assert result.scanned == 0
        assert result.locked == 0

    async def test_invalid_days_falls_back_to_default(self) -> None:
        """非法天数回落缺省阈值（180 天）：200 天未登录仍命中。"""
        user = await self.create_user(suffix="inactive-invalid")
        user.last_login_at = _NOW - timedelta(days=200)
        await self.db.commit()

        result = await self._service("abc").scan_inactive(now=_NOW, user_ids=ConcurrentStableList((int(user.id),)))

        assert result.locked == 1

    async def test_enabled_boundary_keeps_user_out(self) -> None:
        """最近登录在阈值内的用户不在候选（不锁定）。"""
        user = await self.create_user(suffix="inactive-fresh")
        user.last_login_at = _NOW - timedelta(days=1)
        await self.db.commit()

        result = await self._service("30").scan_inactive(now=_NOW, user_ids=ConcurrentStableList((int(user.id),)))

        assert result.scanned == 0


class TestManualLockAndUnlock(PlatformTenantDbCase):
    """手动锁定与解锁。"""

    def _service(self) -> AccountLockService:
        """构造账号锁定服务（默认天数）。

        Returns:
            AccountLockService: 服务实例。
        """
        return AccountLockService(
            UserRepository(self.session),
            AccountLockRepository(self.session),
            self.uow,
            _ConfigProbe("180"),
        )

    async def test_lock_absent_user(self) -> None:
        """目标用户不存在（10002）。"""
        with pytest.raises(NotFoundError):
            await self._service().lock_manual(_ABSENT_ID)

    async def test_lock_manual_writes_lock_and_sentinel(self) -> None:
        """手动锁定落 `manual` 锁、写远端哨兵、原因缺省为默认文案。"""
        user = await self.create_user(suffix="manual-lock")
        actor = 700_001

        lock = await self._service().lock_manual(int(user.id), actor=actor, now=_NOW)

        assert lock.lock_type == LOCK_TYPE_MANUAL
        assert lock.reason == MANUAL_LOCK_REASON
        assert lock.locked_by == actor
        assert lock.expire_at is None
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.locked_until == MANUAL_LOCK_SENTINEL

    async def test_lock_manual_is_idempotent(self) -> None:
        """已生效锁直接返回既有记录（不重复落库）。"""
        user = await self.create_user(suffix="manual-idem")
        service = self._service()
        first = await service.lock_manual(int(user.id), now=_NOW)
        second = await service.lock_manual(int(user.id), now=_NOW)

        assert second.id == first.id

    async def test_unlock_absent_lock(self) -> None:
        """锁定记录不存在（30007）。"""
        with pytest.raises(AccountLockNotFoundError):
            await self._service().unlock(_ABSENT_ID)

    async def test_unlock_clears_account_state(self) -> None:
        """解锁：清账号锁定与失败计数，回填解锁人与方式。"""
        user = await self.create_user(suffix="manual-unlock")
        service = self._service()
        lock = await service.lock_manual(int(user.id), now=_NOW)
        user.failed_count = 4
        await self.db.commit()

        unlocked = await service.unlock(int(lock.id), actor=700_002, now=_NOW)

        assert unlocked.unlock_mode == UNLOCK_MODE_MANUAL
        assert unlocked.unlock_by == 700_002
        assert unlocked.unlock_at == _NOW
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.locked_until is None
        assert stored.failed_count == 0

    async def test_unlock_twice_rejected(self) -> None:
        """已解锁记录再解锁即拒（30007）。"""
        user = await self.create_user(suffix="manual-twice")
        service = self._service()
        lock = await service.lock_manual(int(user.id), now=_NOW)
        await service.unlock(int(lock.id), now=_NOW)

        with pytest.raises(AccountLockNotFoundError):
            await service.unlock(int(lock.id), now=_NOW)

    async def test_unlock_when_user_removed_still_closes_lock(self) -> None:
        """用户已不存在时只关闭锁记录（不报错）。"""
        user = await self.create_user(suffix="manual-ghost")
        service = self._service()
        lock = await service.lock_manual(int(user.id), now=_NOW)
        await UserRepository(self.session).soft_delete(int(user.id))
        await self.db.commit()

        unlocked = await service.unlock(int(lock.id), now=_NOW)

        assert unlocked.unlock_mode == UNLOCK_MODE_MANUAL


class TestLockQuery(PlatformTenantDbCase):
    """锁定记录列表与详情。"""

    def _service(self) -> AccountLockService:
        """构造账号锁定服务。

        Returns:
            AccountLockService: 服务实例。
        """
        return AccountLockService(
            UserRepository(self.session),
            AccountLockRepository(self.session),
            self.uow,
            _ConfigProbe("180"),
        )

    async def test_list_and_detail(self) -> None:
        """列表按筛选返回本用例记录与总数；详情含已解锁记录。"""
        user = await self.create_user(suffix="query-lock")
        service = self._service()
        lock = await service.lock_manual(int(user.id), now=_NOW)

        rows, total = await service.list_locks(
            BasePageQuery(page=1, size=10), user_id=int(user.id), lock_type=LOCK_TYPE_MANUAL
        )
        detail = await service.detail(int(lock.id))

        assert [row.id for row in rows] == [lock.id]
        assert total == 1
        assert detail.id == lock.id

    async def test_detail_absent(self) -> None:
        """详情不存在（30007）。"""
        with pytest.raises(AccountLockNotFoundError):
            await self._service().detail(_ABSENT_ID)
