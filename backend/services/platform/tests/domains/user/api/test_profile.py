"""个人中心偏好端点（Kiwi 3096）：读取 / 部分更新 / 清空与非法值拒绝。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
import pytest

from tests_support.auth import auth_headers
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3096)

_API = "/api/v1/profile/preferences"


class TestProfilePreferenceApi(PlatformTenantSessionCase):
    """本人语言 / 时区偏好的读写（以自造主体登录，只读写自己的行）。"""

    @asynccontextmanager
    async def _as(self, user_id: int) -> AsyncGenerator[httpx.AsyncClient]:
        """以指定用户为登录主体建客户端。

        Args:
            user_id: 用户主键。

        Yields:
            httpx.AsyncClient: 该主体登录的客户端。
        """
        identity = str(user_id)
        headers = dict(auth_headers(subject=identity, session_id=identity))
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
            yield client

    async def test_read_returns_effective_values(self) -> None:
        """读取回带生效语言与生效时区（未设置时按缺省派生）。"""
        user = await self.create_user(suffix="api-profile-get")

        async with self._as(int(user.id)) as client:
            response = await client.get(_API)

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["locale"] is None
        assert data["effective_locale"] != ""
        assert data["effective_timezone"] != ""

    async def test_update_timezone(self) -> None:
        """设置时区后回显存值与生效值。"""
        user = await self.create_user(suffix="api-profile-put")

        async with self._as(int(user.id)) as client:
            response = await client.put(_API, json={"timezone": "America/New_York"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["timezone"] == "America/New_York"
        assert data["effective_timezone"] == "America/New_York"

    async def test_clears_with_null(self) -> None:
        """显式 null 清空存值并回落缺省生效值。"""
        user = await self.create_user(suffix="api-profile-clear", timezone="UTC")

        async with self._as(int(user.id)) as client:
            response = await client.put(_API, json={"timezone": None})

        assert response.status_code == 200
        assert response.json()["data"]["timezone"] is None

    async def test_rejects_unknown_locale(self) -> None:
        """语言未登记（44010）。"""
        user = await self.create_user(suffix="api-profile-locale")

        async with self._as(int(user.id)) as client:
            response = await client.put(_API, json={"locale": "xx-YY"})

        assert response.json()["code"] == 44010

    async def test_rejects_invalid_timezone(self) -> None:
        """时区非法（44009）。"""
        user = await self.create_user(suffix="api-profile-zone")

        async with self._as(int(user.id)) as client:
            response = await client.put(_API, json={"timezone": "Mars/Base"})

        assert response.json()["code"] == 44009

    async def test_rejects_empty_update(self) -> None:
        """未提供任何字段（10001）。"""
        user = await self.create_user(suffix="api-profile-empty")

        async with self._as(int(user.id)) as client:
            response = await client.put(_API, json={})

        assert response.json()["code"] == 10001

    async def test_unknown_subject_is_reported(self) -> None:
        """登录主体在库里不存在（30002）。"""
        async with self._as(9_000_000_000_000_000_001) as client:
            response = await client.get(_API)

        assert response.status_code == 404
        assert response.json()["code"] == 30002
