"""不活跃扫描内部端点（Kiwi 3093）：限定范围扫描与全量扫描。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.models.platform.user import SysUser
from bms_platform.domains.user.services.account_lock import INACTIVE_LOCK_SENTINEL
from tests_support.cases import PlatformTenantSessionCase
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3093)

_API = "/api/v1/platform/internal/account-locks/scan-inactive"


class TestInternalInactiveScanApi(PlatformTenantSessionCase):
    """手动 / 运维触发的不活跃扫描。"""

    async def test_scan_scoped_candidates(self) -> None:
        """限定范围内扫描：长期未登录账号被锁定并写哨兵。"""
        user = await self.create_user(suffix="int-scan")
        user.last_login_at = datetime(2000, 1, 1)
        await self.db.commit()

        async with service_client(self.app, "identity") as client:
            response = await client.post(_API, json={"user_ids": [int(user.id)]})

        data = response.json()["data"]
        # 共享库叠加：别的扫描用例可能已先锁同一批候选，故只做下界与「本用户确已锁定」断言
        assert data["scanned"] >= 1
        assert data["locked"] <= 1
        stored = await self.session.get(SysUser, int(user.id), populate_existing=True)
        assert stored is not None
        assert stored.locked_until == INACTIVE_LOCK_SENTINEL

    async def test_scan_is_idempotent(self) -> None:
        """重复扫描不重复锁定（幂等）。"""
        user = await self.create_user(suffix="int-scan-idem")
        user.last_login_at = datetime(2000, 1, 1)
        await self.db.commit()

        async with service_client(self.app, "platform") as client:
            first = await client.post(_API, json={"user_ids": [int(user.id)]})
            second = await client.post(_API, json={"user_ids": [int(user.id)]})

        assert first.json()["code"] == 0
        assert second.json()["data"]["locked"] == 0
        stored = await self.session.get(SysUser, int(user.id), populate_existing=True)
        assert stored is not None
        assert stored.locked_until == INACTIVE_LOCK_SENTINEL

    async def test_rejects_user_token(self) -> None:
        """用户票据不得访问内部端点（401 / 403）。"""
        response = await self.http.post(_API, json={})

        assert response.status_code in (401, 403)
