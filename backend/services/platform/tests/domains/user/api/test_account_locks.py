"""账号锁定端点（Kiwi 3090）：列表筛选与用户回显 / 详情 / 手动锁定幂等 / 解锁与重复解锁。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.models.platform.user import LOCK_TYPE_MANUAL, SysAccountLock
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3090)

_API = "/api/v1/account-locks"
_ABSENT_ID = 9_000_000_000_000_000_001


class TestAccountLockApi(PlatformTenantSessionCase):
    """锁定记录的查询与手动操作。"""

    async def _lock(self, user_id: int, *, lock_type: str = LOCK_TYPE_MANUAL) -> SysAccountLock:
        """造一条未解锁锁定记录。

        Args:
            user_id: 用户主键。
            lock_type: 锁定类型。

        Returns:
            SysAccountLock: 已提交的锁定记录。
        """
        lock = SysAccountLock(mid=user_id, lock_type=lock_type, reason="测试", locked_at=datetime(2026, 11, 1))
        self.db.add(lock)
        await self.db.commit()
        return lock

    async def test_list_echoes_username(self) -> None:
        """列表按用户筛选，并同库回显账号与姓名。"""
        user = await self.create_user(suffix="api-lock-list")
        lock = await self._lock(int(user.id))

        response = await self.http.get(_API, params={"user_id": int(user.id), "lock_type": LOCK_TYPE_MANUAL})

        assert response.status_code == 200
        data = response.json()["data"]
        assert [item["id"] for item in data["list"]] == [str(lock.id)]
        assert data["list"][0]["username"] == user.username
        assert data["list"][0]["name"] == user.name
        assert data["total"] == 1  # premise: own-data 按用户主键精确筛选，断言只含本用例造的锁定行

    async def test_list_without_matches_returns_empty_page(self) -> None:
        """无锁定记录的用户：空页（不触发用户回显批量取数）。"""
        user = await self.create_user(suffix="api-lock-none")

        response = await self.http.get(_API, params={"user_id": int(user.id)})

        assert response.status_code == 200
        data = response.json()["data"]
        assert not data["list"]
        assert data["total"] == 0  # premise: own-data 按用户主键精确筛选，本用例用户未造任何锁定行

    async def test_list_rejects_invalid_lock_type(self) -> None:
        """锁定类型取值非法（10001）。"""
        response = await self.http.get(_API, params={"lock_type": "unknown"})

        assert response.json()["code"] == 10001

    async def test_detail_and_absent(self) -> None:
        """详情回带类型；不存在（30007，业务失败）。"""
        user = await self.create_user(suffix="api-lock-detail")
        lock = await self._lock(int(user.id))

        found = await self.http.get(f"{_API}/{lock.id}")
        absent = await self.http.get(f"{_API}/{_ABSENT_ID}")

        assert found.json()["data"]["lock_type"] == LOCK_TYPE_MANUAL
        assert absent.status_code == 200
        assert absent.json()["code"] == 30007

    async def test_manual_lock_is_idempotent(self) -> None:
        """手动锁定返回 manual 锁；重复调用返回同一条。"""
        user = await self.create_user(suffix="api-lock-manual")

        first = await self.http.post(_API, json={"user_id": int(user.id), "reason": "风控"})
        second = await self.http.post(_API, json={"user_id": int(user.id), "reason": "风控"})

        assert first.json()["code"] == 0
        assert first.json()["data"]["lock_type"] == LOCK_TYPE_MANUAL
        assert first.json()["data"]["reason"] == "风控"
        assert first.json()["data"]["id"] == second.json()["data"]["id"]

    async def test_manual_lock_absent_user(self) -> None:
        """目标用户不存在（10002 / 404）。"""
        response = await self.http.post(_API, json={"user_id": _ABSENT_ID})

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_unlock_then_repeat(self) -> None:
        """解锁回填解锁方式；重复解锁（30007）。"""
        user = await self.create_user(suffix="api-lock-unlock")
        created = await self.http.post(_API, json={"user_id": int(user.id)})
        lock_id = created.json()["data"]["id"]

        unlocked = await self.http.put(f"{_API}/{lock_id}/unlock")
        repeated = await self.http.put(f"{_API}/{lock_id}/unlock")

        assert unlocked.json()["data"]["unlock_mode"] == "manual"
        assert unlocked.json()["data"]["unlock_at"] is not None
        assert repeated.json()["code"] == 30007
