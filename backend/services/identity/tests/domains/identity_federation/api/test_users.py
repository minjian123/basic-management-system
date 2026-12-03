"""身份绑定查询端点（`GET /api/v1/users/{user_id}/identities`）：只读平台库映射。

端点是「按本地用户反查」的只读面：不建号、不改映射，越权判定随 RBAC 收口（本阶段超管口径）。
共享平台库叠加语义下，断言一律按「本用例造的映射」收敛，不与他人行比较条数。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.service_cases import IdentityPlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3473)


class _Case(IdentityPlatformSessionCase):
    """本文件共用：端点路径与无登录态客户端。"""

    def url(self, user_id: int) -> str:
        """映射查询路径。

        Args:
            user_id: 本地用户主键。

        Returns:
            str: 请求路径。
        """
        return f"/api/v1/users/{user_id}/identities"

    def anonymous(self) -> httpx.AsyncClient:
        """无认证头的客户端（验证 401）。

        Returns:
            httpx.AsyncClient: 不带 Authorization 的客户端。
        """
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test", headers={"Accept-Language": "zh-CN"}
        )


class TestListIdentities(_Case):
    """反查绑定。"""

    async def test_returns_own_bindings(self) -> None:
        """返回该用户的全部绑定（映射键 / 外部主体 / 租户主键三段齐全）。"""
        user_id = self.user_id()
        await self.create_user_identity(suffix="a", user_id=user_id)
        await self.create_user_identity(suffix="b", user_id=user_id)

        response = await self.http.get(self.url(user_id))

        self.assert_no_error(response)
        items = response.json()["data"]["items"]
        assert [item["external_id"] for item in items] == [self.ns.code("a"), self.ns.code("b")]
        assert [item["idp_key"] for item in items] == [
            f"1001:{self.ns.code('a')}",
            f"1001:{self.ns.code('b')}",
        ]
        assert {item["tenant_id"] for item in items} == {"1001"}

    async def test_other_users_bindings_excluded(self) -> None:
        """别的用户的绑定不出现在本用户结果里（按用户收敛）。"""
        mine = self.user_id()
        other = mine + 1
        await self.create_user_identity(suffix="mine", user_id=mine)
        await self.create_user_identity(suffix="other", user_id=other)

        response = await self.http.get(self.url(mine))

        items = response.json()["data"]["items"]
        assert [item["external_id"] for item in items] == [self.ns.code("mine")]

    async def test_no_binding_returns_empty(self) -> None:
        """无绑定的用户 → 空清单。"""
        response = await self.http.get(self.url(self.user_id() + 7777))

        assert response.json()["data"]["items"] == []  # premise: own-data 主键按命名空间派生 + 偏移，他人行不会落上

    async def test_unauthorized_without_token(self) -> None:
        """无登录态 → 401。"""
        async with self.anonymous() as client:
            response = await client.get(self.url(self.user_id()))

        assert response.status_code == 401
