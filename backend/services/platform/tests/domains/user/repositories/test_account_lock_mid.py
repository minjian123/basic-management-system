"""账号锁定仓储按 `mid` 归属（02_15 明细归属列收口，Kiwi 3088）。

守三处改动：`get_active_by_user` / `get_open_by_user` / `list_open_by_user` 的归属条件。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.models.platform.user import SysAccountLock, SysUser
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3088)


class TestAccountLockRepository(PlatformTenantDbCase):
    """`sys_account_lock.mid` 的读路径。"""

    async def test_active_and_open_lock_by_mid(self) -> None:
        """生效锁 / 未解锁记录 / 未解锁清单均按 `mid` 命中。"""
        user = SysUser(username=self.ns.code("lock-user"), password_hash="x", name="锁定用户")
        self.db.add(user)
        await self.db.flush()
        now = datetime.now(UTC).replace(tzinfo=None)
        self.db.add(SysAccountLock(mid=int(user.id), lock_type="manual", locked_at=now, reason="测试"))
        await self.db.flush()

        repository = AccountLockRepository(self.db)

        active = await repository.get_active_by_user(int(user.id))
        assert active is not None
        assert int(active.mid) == int(user.id)

        opened = await repository.get_open_by_user(int(user.id))
        assert opened is not None
        assert int(opened.mid) == int(user.id)

        listed = await repository.list_open_by_user(int(user.id))
        assert len(listed) == 1
        assert await repository.count_filtered(user_id=int(user.id)) == 1
