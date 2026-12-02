"""内部授权视图端点（Kiwi 3328）：双模鉴权、二选一维度与服务的读取范围。

口径：
- 登录态需 `capability-grant:query` 权限码（系统管理员豁免）；
- 服务身份只许读「本服务承载的业务域」（provider 维）或「本服务作为消费方」（consumer 维），
  越界 403 + 30001；
- 暴露面只有「能力 × 消费方 + 提供方域 / 类别 + 有效期」，不含运营字段；
- 组合池按用例独占（并行档下同文件用例可能分到不同 worker，共用组合会撞唯一约束）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_capability_grant, seed_capability_grant
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3328)

_API = "/api/v1/platform/internal/capability-grants"


class _InternalGrantCase(PlatformSessionCase):
    """内部授权视图用例构造（按用例造自造组合 + 收尾硬删）。"""

    _ids: ConcurrentStableList[int]

    async def setup_layer(self) -> None:
        """前置：清空自造行登记。"""
        await super().setup_layer()
        self._ids = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造组合行。"""
        for row_id in self._ids:
            await drop_capability_grant(self.session, row_id)
        await super().cleanup_layer()

    async def create_grant(self, *, capability: str, consumer: str) -> int:
        """造一条启用授权并登记收尾清理。"""
        row_id = await seed_capability_grant(self.session, capability_name=capability, consumer_key=consumer)
        self._ids.add(row_id)
        return row_id


class TestInternalGrantViewApi(_InternalGrantCase):
    """登录态视图。"""

    async def test_view_by_provider(self) -> None:
        """按提供方业务域取出授权（能力属于该域）。"""
        await self.create_grant(capability="notification.read", consumer="file")

        response = await self.http.get(_API, params={"provider": "notification"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["provider"] == "notification"
        assert data["consumer"] is None
        grants = [
            item
            for item in data["grants"]
            if item["capability_name"] == "notification.read" and item["consumer_key"] == "file"
        ]
        assert grants
        assert grants[0]["domain"] == "notification"
        assert grants[0]["kind"] == "read"

    async def test_view_by_consumer(self) -> None:
        """按消费方取出授权记录。"""
        await self.create_grant(capability="notification.read", consumer="search")

        response = await self.http.get(_API, params={"consumer": "search"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["consumer"] == "search"
        assert data["provider"] is None
        assert "notification.read" in [item["capability_name"] for item in data["grants"]]

    async def test_requires_exactly_one_dimension(self) -> None:
        """provider / consumer 须且只须给一个。"""
        missing = await self.http.get(_API)
        both = await self.http.get(_API, params={"provider": "notification", "consumer": "file"})

        assert missing.status_code == 200
        assert missing.json()["code"] == 10001
        assert both.status_code == 200
        assert both.json()["code"] == 10001


class TestInternalGrantServiceScopeApi(_InternalGrantCase):
    """服务身份的读取范围。"""

    async def test_service_can_read_own_consumer_dimension(self) -> None:
        """服务读「自己作为消费方」的记录放行。"""
        await self.create_grant(capability="notification.read", consumer="notification")

        async with service_client(self.app, "notification") as client:
            response = await client.get(_API, params={"consumer": "notification"})

        assert response.status_code == 200
        assert "notification.read" in [item["capability_name"] for item in response.json()["data"]["grants"]]

    async def test_service_cannot_read_other_consumer(self) -> None:
        """服务读他人消费方的记录越界 403 + 30001。"""
        await self.create_grant(capability="notification.read", consumer="ai")

        async with service_client(self.app, "identity") as client:
            response = await client.get(_API, params={"consumer": "ai"})

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_service_can_read_own_domain(self) -> None:
        """服务读自己承载的业务域（provider 维）放行。"""
        async with service_client(self.app, "notification") as client:
            response = await client.get(_API, params={"provider": "notification"})

        assert response.status_code == 200

    async def test_service_cannot_read_unowned_domain(self) -> None:
        """服务读不承载的业务域越界 403 + 30001。"""
        async with service_client(self.app, "notification") as client:
            response = await client.get(_API, params={"provider": "user"})

        assert response.status_code == 403
        assert response.json()["code"] == 30001
