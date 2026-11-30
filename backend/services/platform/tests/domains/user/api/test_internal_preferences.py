"""内部偏好读取端点（Kiwi 3094）：批量取值 / 时区回带 / 主键非法拒绝。"""

from __future__ import annotations

import pytest

from bms_core.models.platform.user import SysUserPreference
from tests_support.cases import PlatformTenantSessionCase
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3094)

_API = "/api/v1/platform/internal/preferences/resolve"


class TestInternalPreferenceApi(PlatformTenantSessionCase):
    """通知服务按用户批量取偏好（只含存在的键）。"""

    async def test_resolve_returns_values_and_timezone(self) -> None:
        """命中键回带值，并回带用户时区。"""
        user = await self.create_user(suffix="int-pref", timezone="Asia/Shanghai")
        self.db.add(SysUserPreference(mid=int(user.id), pref_key="notify.channel", pref_value='"sms"'))
        await self.db.commit()

        async with service_client(self.app, "notification") as client:
            response = await client.post(
                _API,
                json={"user_id": str(int(user.id)), "keys": ["notify.channel", "notify.missing"]},
            )

        data = response.json()["data"]
        assert data["values"] == {"notify.channel": "sms"}
        assert data["timezone"] == "Asia/Shanghai"

    async def test_resolve_missing_user_has_no_timezone(self) -> None:
        """用户不存在：偏好为空、时区为空（不报错）。"""
        async with service_client(self.app, "notification") as client:
            response = await client.post(_API, json={"user_id": "9000000000000000001", "keys": ["notify.channel"]})

        data = response.json()["data"]
        assert not data["values"]
        assert data["timezone"] is None

    async def test_resolve_rejects_non_numeric_user_id(self) -> None:
        """用户主键非十进制字符串（10001）。"""
        async with service_client(self.app, "notification") as client:
            response = await client.post(_API, json={"user_id": "abc", "keys": ["notify.channel"]})

        assert response.json()["code"] == 10001

    async def test_rejects_other_service(self) -> None:
        """非白名单服务（如 identity）不得访问（401 / 403）。"""
        async with service_client(self.app, "identity") as client:
            response = await client.post(_API, json={"user_id": "1", "keys": []})

        assert response.status_code in (401, 403)
