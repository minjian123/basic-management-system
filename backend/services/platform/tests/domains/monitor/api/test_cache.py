"""缓存统计按前缀清理与热数据刷新（Kiwi 3647）：系统档 HTTP 鉴权 / 权限 / 前置拒绝。

覆盖口径：
- `GET /api/v1/monitor/cache/stats`：`monitor:view` 鉴权、完整统计视图、无敏感值与缓存值；
- `POST /api/v1/monitor/cache/clean`：`monitor:cache` 鉴权、401 / 403 + 30001、非法 / 持久 / 未知前缀前置拒绝
  （零删除）；
- `POST /api/v1/monitor/cache/refresh`：`monitor:cache` 鉴权、401 / 403 + 30001、显式域前置拒绝（不执行真实刷新）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from tests_support.auth import auth_headers
from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3647)

_STATS_API = "/api/v1/monitor/cache/stats"
_CLEAN_API = "/api/v1/monitor/cache/clean"
_REFRESH_API = "/api/v1/monitor/cache/refresh"


class TestCacheStatsApi(PlatformCase):
    """缓存统计接口（只读）。"""

    async def test_stats_returns_full_view_without_sensitive_values(self) -> None:
        """默认装配返回完整统计视图：内存 / 分布 / 有效白名单 / 刷新域，不含敏感值。"""
        response = await self.http.get(_STATS_API)

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert set(data) == {
            "scanned_keys",
            "scan_limit",
            "truncated",
            "total_keys",
            "memory",
            "domains",
            "allowed_prefixes",
            "refresh_domains",
        }
        assert data["scan_limit"] == 10000
        assert isinstance(data["truncated"], bool)
        assert isinstance(data["total_keys"], int)
        assert set(data["memory"]) == {
            "used_memory_bytes",
            "used_memory_human",
            "maxmemory_bytes",
            "maxmemory_human",
            "maxmemory_policy",
        }
        assert isinstance(data["domains"], list)
        for item in data["domains"]:
            assert set(item) == {"domain", "category", "key_count", "cleanable", "refreshable"}
        assert data["allowed_prefixes"] == [
            "dict",
            "config",
            "i18n",
            "menu",
            "help",
            "tenant",
            "permission",
            "perm",
            "dashboard",
            "form",
            "generic",
        ]
        assert data["refresh_domains"] == [
            "dict",
            "config",
            "i18n",
            "menu",
            "help",
            "tenant",
            "permission",
            "dashboard",
            "form",
        ]
        text = response.text
        assert "redis://" not in text
        assert "password" not in text
        assert "postgresql" not in text

    async def test_stats_forbidden_without_permission(self) -> None:
        """无 `monitor:view` 的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            response = await client.get(_STATS_API)

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_stats_unauthorized_without_credentials(self) -> None:
        """无凭证：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            response = await client.get(_STATS_API)

        assert response.status_code == 401


class TestCacheCleanApi(PlatformCase):
    """按前缀清理接口（前置拒绝；不做真实成功清理）。"""

    async def test_clean_invalid_prefix_93102(self) -> None:
        """空 / 通配符前缀 → 400 + 93102，零删除。"""
        for prefix in ("", "Bad*", "dict:x"):
            response = await self.http.post(_CLEAN_API, json={"prefix": prefix})
            assert response.status_code == 400
            assert response.json()["code"] == 93102

    async def test_clean_persistent_prefix_93103(self) -> None:
        """持久状态前缀 → 403 + 93103，零删除。"""
        response = await self.http.post(_CLEAN_API, json={"prefix": "lock"})

        assert response.status_code == 403
        assert response.json()["code"] == 93103

    async def test_clean_unknown_prefix_93101(self) -> None:
        """未登记前缀 → 400 + 93101，零删除。"""
        response = await self.http.post(_CLEAN_API, json={"prefix": "not_registered"})

        assert response.status_code == 400
        assert response.json()["code"] == 93101

    async def test_clean_forbidden_without_permission(self) -> None:
        """无 `monitor:cache` 的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            response = await client.post(_CLEAN_API, json={"prefix": "dict"})

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_clean_unauthorized_without_credentials(self) -> None:
        """无凭证：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            response = await client.post(_CLEAN_API, json={"prefix": "dict"})

        assert response.status_code == 401


class TestCacheRefreshApi(PlatformCase):
    """热数据刷新接口（显式域前置拒绝；不执行真实刷新）。"""

    async def test_refresh_invalid_domain_93102(self) -> None:
        """显式域形态非法 → 400 + 93102。"""
        response = await self.http.post(_REFRESH_API, json={"domains": ["Bad*"]})

        assert response.status_code == 400
        assert response.json()["code"] == 93102

    async def test_refresh_persistent_domain_93103(self) -> None:
        """显式域为持久状态前缀 → 403 + 93103。"""
        response = await self.http.post(_REFRESH_API, json={"domains": ["lock"]})

        assert response.status_code == 403
        assert response.json()["code"] == 93103

    async def test_refresh_unknown_domain_93101(self) -> None:
        """显式域未登记 → 400 + 93101。"""
        response = await self.http.post(_REFRESH_API, json={"domains": ["not_registered"]})

        assert response.status_code == 400
        assert response.json()["code"] == 93101

    async def test_refresh_forbidden_without_permission(self) -> None:
        """无 `monitor:cache` 的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            response = await client.post(_REFRESH_API, json={"domains": ["dict"]})

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_refresh_unauthorized_without_credentials(self) -> None:
        """无凭证：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            response = await client.post(_REFRESH_API, json={"domains": ["dict"]})

        assert response.status_code == 401
