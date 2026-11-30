"""内部凭据服务（Kiwi 3109）：校验与重哈希 / 有效期强制改密 / 改密策略 / 登录态写回 / 历史解析。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.models.platform.user import LOCK_TYPE_FAIL_LIMIT, UNLOCK_MODE_AUTO, SysAccountLock
from bms_core.password.base import BasePasswordPolicy
from bms_core.password.null import NullPasswordPolicy
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.credentials import CredentialService, parse_password_history
from tests_support.cases import PlatformTenantDbCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3109)

_PASSWORD = "Passw0rd!"
_PAST = datetime(2026, 1, 1, 0, 0, 0)
_FUTURE = datetime(2027, 1, 1, 0, 0, 0)


class _PolicyProbe(BasePasswordPolicy):
    """可配密码策略替身：分别控制复杂度、有效期与历史重复。"""

    auto_register = False

    def __init__(
        self,
        *,
        violations: ConcurrentStableFrozenList[str] | None = None,
        expired: bool = False,
        reused: bool = False,
        history_count: int = 5,
    ) -> None:
        self._violations = violations or ConcurrentStableFrozenList()
        self._expired = expired
        self._reused = reused
        self._history_count = history_count

    async def validate(self, password: str, *, username: str | None = None) -> ConcurrentStableList[str]:
        """返回预设违规清单。

        Args:
            password: 密码明文。
            username: 账号名。

        Returns:
            ConcurrentStableList[str]: 违规原因码。
        """
        del password, username
        return ConcurrentStableList(self._violations)

    async def expired(self, pwd_changed_at: datetime, *, now: datetime | None = None) -> bool:
        """返回预设的有效期判定。

        Args:
            pwd_changed_at: 改密时间。
            now: 当前时间。

        Returns:
            bool: 是否过期。
        """
        del pwd_changed_at, now
        return self._expired

    async def reused(self, password: str, *, history: ConcurrentStableList[str]) -> bool:
        """返回预设的历史重复判定。

        Args:
            password: 密码明文。
            history: 历史密码。

        Returns:
            bool: 是否重复。
        """
        del password, history
        return self._reused

    async def history_count(self) -> int:
        """返回预设的历史保留条数。

        Returns:
            int: 条数。
        """
        return self._history_count


def _hasher(iterations: int = PBKDF2_MIN_ITERATIONS) -> Pbkdf2PasswordHasher:
    """构造 PBKDF2 哈希器。

    Args:
        iterations: 迭代次数（不低于下限）。

    Returns:
        Pbkdf2PasswordHasher: 哈希器。
    """
    return Pbkdf2PasswordHasher(iterations=iterations)


class TestCredentialVerify(PlatformTenantDbCase):
    """口令校验：命中 / 不命中 / 锁定 / 重哈希 / 超期。"""

    def _service(
        self, hasher: Pbkdf2PasswordHasher | None = None, policy: BasePasswordPolicy | None = None
    ) -> CredentialService:
        """构造凭据服务。

        Args:
            hasher: 哈希器（缺省按较小合法迭代数）。
            policy: 密码策略（缺省恒定通过）。

        Returns:
            CredentialService: 服务实例。
        """
        return CredentialService(
            UserRepository(self.session),
            hasher or _hasher(),
            self.uow,
            policy or NullPasswordPolicy(),
            AccountLockRepository(self.session),
        )

    async def test_absent_account(self) -> None:
        """账号不存在：found=False、status 空、无用户概要。"""
        result = await self._service().verify(self.ns.code("absent"), _PASSWORD)

        assert result.found is False
        assert result.valid is False
        assert result.status == ""
        assert result.user is None

    async def test_wrong_password(self) -> None:
        """口令不匹配：valid=False 但用户概要回带。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-wrong", password_hash=hasher.hash(_PASSWORD))

        result = await self._service(hasher).verify(user.username, "wrong")

        assert result.found is True
        assert result.valid is False
        assert result.user is not None
        assert result.user.id == user.id

    async def test_correct_password_reports_summary(self) -> None:
        """口令匹配：valid=True、status 与语言时区回带。"""
        hasher = _hasher()
        user = await self.create_user(
            suffix="cred-ok",
            password_hash=hasher.hash(_PASSWORD),
            locale="zh-CN",
            timezone="Asia/Shanghai",
        )

        result = await self._service(hasher).verify(user.username, _PASSWORD)

        assert result.valid is True
        assert result.locked is False
        assert result.status == "enabled"
        assert result.user is not None
        assert result.user.locale == "zh-CN"
        assert result.user.timezone == "Asia/Shanghai"

    async def test_locked_account_flag(self) -> None:
        """账号处于锁定期：locked=True（校验本身不做拦截）。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-locked", password_hash=hasher.hash(_PASSWORD))
        user.locked_until = _FUTURE
        await self.db.commit()

        result = await self._service(hasher).verify(user.username, _PASSWORD)

        assert result.locked is True

    async def test_rehash_when_parameters_upgraded(self) -> None:
        """旧参数哈希命中时按当前参数重算回写（rehashed=True）。"""
        old = _hasher(PBKDF2_MIN_ITERATIONS)
        user = await self.create_user(suffix="cred-rehash", password_hash=old.hash(_PASSWORD))
        current = _hasher(PBKDF2_MIN_ITERATIONS * 2)

        result = await self._service(current).verify(user.username, _PASSWORD)

        assert result.valid is True
        assert result.rehashed is True
        assert current.verify(_PASSWORD, await self._hash_of(user.id)) is True

    async def test_expired_password_sets_reset_required(self) -> None:
        """密码超有效期：置强制改密标志并回写。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-expired", password_hash=hasher.hash(_PASSWORD))
        user.pwd_changed_at = _PAST
        user.pwd_reset_required = False
        await self.db.commit()

        result = await self._service(hasher, _PolicyProbe(expired=True)).verify(user.username, _PASSWORD)

        assert result.valid is True
        assert result.pwd_reset_required is True
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.pwd_reset_required is True

    async def _hash_of(self, user_id: int) -> str:
        """取用户当前口令哈希（重哈希断言用）。

        Args:
            user_id: 用户主键。

        Returns:
            str: 口令哈希。
        """
        row = await UserRepository(self.session).get_by_id(user_id)
        assert row is not None
        return row.password_hash


class TestCredentialUpdatePassword(PlatformTenantDbCase):
    """改密：策略闸门、历史重复与历史保留。"""

    def _service(self, policy: BasePasswordPolicy | None = None) -> CredentialService:
        """构造凭据服务。

        Args:
            policy: 密码策略。

        Returns:
            CredentialService: 服务实例。
        """
        return CredentialService(
            UserRepository(self.session),
            _hasher(),
            self.uow,
            policy or NullPasswordPolicy(),
            AccountLockRepository(self.session),
        )

    async def test_absent_account(self) -> None:
        """账号不存在：updated=False、reason=not_found。"""
        result = await self._service().update_password(self.ns.code("absent"), "NewPassw0rd!")

        assert result.updated is False
        assert result.reason == "not_found"

    async def test_policy_violation(self) -> None:
        """复杂度不合规：reason=policy_violation 且带违规清单。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-policy", password_hash=hasher.hash(_PASSWORD))

        result = await self._service(
            _PolicyProbe(violations=ConcurrentStableFrozenList(("too_short", "no_digit")))
        ).update_password(user.username, "short")

        assert result.updated is False
        assert result.reason == "policy_violation"
        assert list(result.violations) == ["too_short", "no_digit"]

    async def test_history_reused(self) -> None:
        """命中历史密码：reason=history_reused。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-history", password_hash=hasher.hash(_PASSWORD))

        result = await self._service(_PolicyProbe(reused=True)).update_password(user.username, "NewPassw0rd!")

        assert result.updated is False
        assert result.reason == "history_reused"

    async def test_success_writes_hash_time_and_history(self) -> None:
        """成功：新哈希生效、变更时间写入、历史保留旧哈希、强制改密标志清零。"""
        hasher = _hasher()
        user = await self.create_user(suffix="cred-success", password_hash=hasher.hash(_PASSWORD))
        old_hash = user.password_hash
        user.pwd_reset_required = True
        await self.db.commit()

        result = await self._service(_PolicyProbe(history_count=3)).update_password(user.username, "NewPassw0rd!")

        assert result.updated is True
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert hasher.verify("NewPassw0rd!", stored.password_hash) is True
        assert stored.pwd_reset_required is False
        assert stored.pwd_changed_at is not None
        history = parse_password_history(stored.pwd_history)
        assert list(history) == [old_hash]

    async def test_keep_history_zero_clears_history(self) -> None:
        """显式 keep_history=0：旧哈希不入历史。"""
        hasher = _hasher()
        user = await self.create_user(
            suffix="cred-keep0",
            password_hash=hasher.hash(_PASSWORD),
        )

        await self._service().update_password(user.username, "NewPassw0rd!", keep_history=0)

        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert not parse_password_history(stored.pwd_history)


class TestCredentialLoginState(PlatformTenantDbCase):
    """登录态写回：成功清零 / 失败累计 / 阈值锁定 / 自动解锁留痕。"""

    def _service(self, *, with_locks: bool = True) -> CredentialService:
        """构造凭据服务。

        Args:
            with_locks: 是否注入锁定仓储（False 走「跳过锁定」兼容分支）。

        Returns:
            CredentialService: 服务实例。
        """
        return CredentialService(
            UserRepository(self.session),
            _hasher(),
            self.uow,
            NullPasswordPolicy(),
            AccountLockRepository(self.session) if with_locks else None,
        )

    async def test_absent_account(self) -> None:
        """账号不存在：失败计数归零。"""
        result = await self._service().apply_login_state(self.ns.code("absent"), success=False)

        assert result.failed_count == 0
        assert result.locked_until is None

    async def test_success_clears_state_and_closes_expired_lock(self) -> None:
        """成功：清零失败计数、清锁定、写最近登录，并关闭已到期的失败锁。"""
        user = await self.create_user(suffix="login-ok")
        user.failed_count = 3
        user.locked_until = _PAST
        await self.db.commit()
        lock = SysAccountLock(
            mid=int(user.id),
            lock_type=LOCK_TYPE_FAIL_LIMIT,
            reason="到期",
            locked_at=_PAST,
            expire_at=_PAST,
        )
        self.db.add(lock)
        await self.db.commit()

        result = await self._service().apply_login_state(user.username, success=True)

        assert result.failed_count == 0
        assert result.locked_until is None
        assert result.last_login_at is not None
        refreshed = await AccountLockRepository(self.session).get(int(lock.id))
        assert refreshed is not None
        assert refreshed.unlock_mode == UNLOCK_MODE_AUTO
        assert refreshed.unlock_at == _PAST

    async def test_failure_accumulates_and_locks(self) -> None:
        """失败：累计计数、写锁定到期并落一条失败锁。"""
        user = await self.create_user(suffix="login-fail")

        result = await self._service().apply_login_state(user.username, success=False, failed_count=5, lock_seconds=600)

        assert result.failed_count == 5
        assert result.locked_until is not None
        locks = await AccountLockRepository(self.session).list_open_by_user(int(user.id))
        fail_locks = [row for row in locks if row.lock_type == LOCK_TYPE_FAIL_LIMIT]
        assert len(fail_locks) == 1
        assert fail_locks[0].expire_at == result.locked_until

    async def test_failure_without_lock_seconds_keeps_existing_deadline(self) -> None:
        """未给锁定时长：只累计计数，不改锁定到期。"""
        user = await self.create_user(suffix="login-nolock")
        user.locked_until = _FUTURE
        await self.db.commit()

        result = await self._service().apply_login_state(user.username, success=False, failed_count=2)

        assert result.locked_until == _FUTURE
        assert not await AccountLockRepository(self.session).list_open_by_user(int(user.id))

    async def test_existing_lock_is_not_duplicated(self) -> None:
        """已有生效锁时不再重复落失败锁（幂等）。"""
        user = await self.create_user(suffix="login-idem")
        existing = SysAccountLock(
            mid=int(user.id),
            lock_type=LOCK_TYPE_FAIL_LIMIT,
            reason="既有",
            locked_at=_PAST,
            expire_at=_FUTURE,
        )
        self.db.add(existing)
        await self.db.commit()

        await self._service().apply_login_state(user.username, success=False, failed_count=9, lock_seconds=600)

        locks = await AccountLockRepository(self.session).list_open_by_user(int(user.id))
        assert len(locks) == 1

    async def test_without_lock_repository_skips_lock_rows(self) -> None:
        """未注入锁定仓储：跳过写锁与自动解锁（向后兼容），状态照常写回。"""
        user = await self.create_user(suffix="login-nolocks")
        service = self._service(with_locks=False)

        failed = await service.apply_login_state(user.username, success=False, failed_count=4, lock_seconds=60)
        succeeded = await service.apply_login_state(user.username, success=True)

        assert failed.failed_count == 4
        assert succeeded.failed_count == 0


class TestPasswordHistoryParsing(PlatformUnitCase):
    """历史密码 JSON 解析：脏值按空、只留字符串项。"""

    async def test_blank_and_dirty_values(self) -> None:
        """空值 / 非法 JSON / 非数组一律空清单。"""
        assert not parse_password_history(None)
        assert not parse_password_history("")
        assert not parse_password_history("{bad json")
        assert not parse_password_history(json.dumps({"a": 1}))

    async def test_filters_non_string_items(self) -> None:
        """数组里非字符串项被过滤（保持先后顺序）。"""
        raw = json.dumps(["h1", 2, None, "h2", {"x": 1}])

        parsed = parse_password_history(raw)

        assert list(parsed) == ["h1", "h2"]
