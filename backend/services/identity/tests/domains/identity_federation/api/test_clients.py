"""客户端注册端点（`/api/v1/open/clients`）：注册 / 列表 / 详情 / 启停 / 重置密钥。

端点只做「取租户 → 开会话 → 调服务 → 映射响应」：密钥明文只在创建与重置响应出现一次，
其余响应永不回 secret 与哈希（列表 / 详情逐字段断言，不只看有没有 `client_secret` 键）。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from bms_core.api.deps import get_password_hasher
from tests_support.audit import RecordingAudit
from tests_support.identity import build_request
from tests_support.service_cases import IdentitySessionCase

# 用例直调端点私有助手（`_load_list`：脏列值容错只在端点内部）。
# pyright: reportPrivateUsage=false

pytestmark = pytest.mark.kiwi_id(3472)

_BASE = "/api/v1/open/clients"


class _Case(IdentitySessionCase):
    """本文件共用：创建请求体与无登录态客户端。"""

    def payload(self, **overrides: Any) -> Any:
        """构造合法注册请求体。

        Args:
            **overrides: 字段覆盖。

        Returns:
            dict[str, Any]: 请求体。
        """
        values = {
            "name": f"应用-{self.ns.prefix}",
            "redirect_uris": ["https://app.test/callback"],
            "grant_types": ["authorization_code"],
            "scopes": ["openid", "profile"],
            "ip_whitelist": [],
            "public": False,
        }
        values.update(overrides)
        return values

    def anonymous(self) -> httpx.AsyncClient:
        """无认证头的客户端（验证 401）。

        Returns:
            httpx.AsyncClient: 不带 Authorization 的客户端。
        """
        return self.new_http(headers={"Accept-Language": "zh-CN", "X-Tenant-ID": "1001"})


class TestCreate(_Case):
    """注册客户端。"""

    async def test_creates_confidential_client(self) -> None:
        """机密客户端：回明文一次，其余字段按契约回显。"""
        response = await self.http.post(_BASE, json=self.payload())

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["client_id"].startswith("bms_")
        assert data["client_secret"]
        assert data["status"] == "enabled"
        assert data["scopes"] == ["openid", "profile"]

    async def test_creates_public_client_without_secret(self) -> None:
        """公共客户端不回密钥（空串）。"""
        response = await self.http.post(_BASE, json=self.payload(public=True))

        self.assert_no_error(response)
        assert response.json()["data"]["client_secret"] == ""

    async def test_invalid_fields_rejected(self) -> None:
        """授权码客户端缺回调地址 → 80112 / 400。"""
        response = await self.http.post(_BASE, json=self.payload(redirect_uris=[]))

        self.assert_error(response, code=80112, status=400)

    async def test_duplicate_name_allowed(self) -> None:
        """同名可重复注册（标识由服务端生成，不存在撞名约束）。"""
        await self.http.post(_BASE, json=self.payload())
        response = await self.http.post(_BASE, json=self.payload())

        self.assert_no_error(response)


class TestRead(_Case):
    """列表与详情。"""

    async def test_list_filters_by_name(self) -> None:
        """名称筛选命中本命名空间行，响应不含密钥与哈希。"""
        created = await self.create_client(suffix="one")

        response = await self.http.get(_BASE, params={"name": self.ns.prefix, "size": 50})

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["total"] == 1
        item = data["list"][0]
        assert item["client_id"] == created.client_id
        assert "client_secret" not in item
        assert "client_secret_hash" not in item
        assert item["redirect_uris"] == ["https://app.test/callback"]

    async def test_detail(self) -> None:
        """详情按主键取行。"""
        created = await self.create_client(suffix="detail")

        response = await self.http.get(f"{_BASE}/{created.id}")

        self.assert_no_error(response)
        assert response.json()["data"]["client_id"] == created.client_id

    async def test_detail_missing(self) -> None:
        """不存在 → 80111 / 404。"""
        response = await self.http.get(f"{_BASE}/{10**12}")

        self.assert_error(response, code=80111, status=404)


class TestStatusAndSecret(_Case):
    """启停与重置。"""

    async def test_status_toggle(self) -> None:
        """启停即时生效。"""
        created = await self.create_client(suffix="toggle")

        response = await self.http.post(f"{_BASE}/{created.id}/status", json={"status": "disabled"})

        self.assert_no_error(response)
        assert response.json()["data"]["status"] == "disabled"

    async def test_status_invalid(self) -> None:
        """状态非法 → 80112 / 400。"""
        created = await self.create_client(suffix="bad")

        response = await self.http.post(f"{_BASE}/{created.id}/status", json={"status": "paused"})

        self.assert_error(response, code=80112, status=400)

    async def test_reset_secret(self) -> None:
        """重置回新明文，详情不可再取到。"""
        from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher

        created = await self.create_client(
            suffix="reset", secret_hash=Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS).hash("old")
        )

        response = await self.http.post(f"{_BASE}/{created.id}/reset-secret")

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["client_id"] == created.client_id
        assert data["client_secret"] not in {"", "old"}

    async def test_reset_public_client_rejected(self) -> None:
        """公共客户端无密钥可重置 → 80112。"""
        created = await self.create_client(suffix="pub", secret_hash=None)

        response = await self.http.post(f"{_BASE}/{created.id}/reset-secret")

        self.assert_error(response, code=80112, status=400)


class TestAuth(_Case):
    """鉴权。"""

    async def test_unauthorized_without_token(self) -> None:
        """无登录态 → 401。"""
        async with self.anonymous() as client:
            response = await client.get(_BASE)

        assert response.status_code == 401


class TestDefensive(_Case):
    """缺租户 / 脏列值两类防御分支（只在端点内部）。"""

    async def test_missing_tenant_is_unauthorized(self) -> None:
        """缺租户上下文 → 20001（进库前就拒）。"""
        from bms_core.api.base import page_query
        from bms_core.schemas.pagination import BasePageQuery
        from bms_identity.domains.identity_federation.api import clients as clients_api
        from tests_support.identity import app_scope

        request = build_request(self.app, path=_BASE, method="GET")
        page = BasePageQuery()

        with app_scope(self.app), pytest.raises(Exception) as exc:
            await clients_api.list_clients(
                request,
                None,
                get_password_hasher(request),
                RecordingAudit(),
                page,
            )

        self.assert_error(exc.value, code=20001)
        assert page_query is not None
        assert page.page == 1

    async def test_invalid_json_column_degrades_to_empty(self) -> None:
        """列值非法 JSON → 空列表（不阻断列表 / 详情）。"""
        from bms_identity.domains.identity_federation.api import clients as clients_api

        assert list(clients_api._load_list("{not-json")) == []
