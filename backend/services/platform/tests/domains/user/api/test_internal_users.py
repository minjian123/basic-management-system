"""用户内部端点（Kiwi 3091）：概要查询 / 重置目标 / 统一建号撞名 / 只读查询出口。"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformTenantSessionCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3091)

_API = "/api/v1/platform/internal/users"
_ABSENT_ID = 9_000_000_000_000_000_001


class TestInternalUserApi(PlatformTenantSessionCase):
    """服务间端点：只接受服务令牌。"""

    async def test_profile_found_and_absent(self) -> None:
        """按主键取概要：命中回带用户，未命中 found=false。"""
        user = await self.create_user(suffix="int-profile")

        async with service_http("platform", "identity") as client:
            found = await client.post(f"{_API}/profile", json={"user_id": int(user.id)})
            absent = await client.post(f"{_API}/profile", json={"user_id": _ABSENT_ID})

        assert found.json()["data"]["found"] is True
        assert found.json()["data"]["user"]["username"] == user.username
        assert absent.json()["data"]["found"] is False

    async def test_reset_target_by_email(self) -> None:
        """按邮箱解析找回密码目标（通道为邮件）。"""
        email = f"{self.ns.code('int-reset')}@example.com"
        await self.create_user(suffix="int-reset", email=email)

        async with service_http("platform", "identity") as client:
            response = await client.post(f"{_API}/reset-target", json={"identifier": email})

        data = response.json()["data"]
        assert data["found"] is True
        assert data["channel"] == "email"
        assert data["deliverable"] is True

    async def test_create_user_and_conflict(self) -> None:
        """统一建号：首次成功、撞名返回 created=false。"""
        username = self.ns.code("int-create")
        existing = await self.create_user(suffix="int-create-dup")

        async with service_http("platform", "identity") as client:
            created = await client.post(f"{_API}/create", json={"username": username, "name": "内部建号"})
            conflict = await client.post(f"{_API}/create", json={"username": existing.username, "name": "撞名"})

        assert created.json()["data"]["created"] is True
        assert created.json()["data"]["user"]["username"] == username
        assert conflict.json()["data"]["created"] is False
        assert conflict.json()["data"]["reason"] == "username_conflict"

    async def test_query_returns_page(self) -> None:
        """只读查询出口按主键集合分页返回。"""
        user = await self.create_user(suffix="int-query")

        async with service_http("platform", "notification") as client:
            response = await client.post(f"{_API}/query", json={"ids": [int(user.id)], "size": 10})

        data = response.json()["data"]
        assert [item["username"] for item in data["list"]] == [user.username]
        assert data["total"] == 1

    async def test_query_role_filter(self) -> None:
        """角色直接分配过滤经角色域公共端口生效。"""
        role = await self.create_role(suffix="int-query-role")
        member = await self.create_user(suffix="int-query-role-member")
        await self.create_user_role(role_id=int(role.id), user_id=int(member.id))

        async with service_http("platform", "notification") as client:
            response = await client.post(f"{_API}/query", json={"role_id": int(role.id), "size": 10})

        data = response.json()["data"]
        assert [item["username"] for item in data["list"]] == [member.username]
        assert data["total"] == 1

    async def test_query_rejects_invalid_status(self) -> None:
        """状态取值非法（10001）。"""
        async with service_http("platform", "notification") as client:
            response = await client.post(f"{_API}/query", json={"status": "frozen"})

        assert response.json()["code"] == 10001

    async def test_rejects_user_token(self) -> None:
        """用户票据不得访问内部端点（401 / 403）。"""
        response = await self.http.post(f"{_API}/profile", json={"user_id": 1})

        assert response.status_code in (401, 403)
