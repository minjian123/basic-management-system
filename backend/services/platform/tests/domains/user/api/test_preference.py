"""用户偏好占位端点（Kiwi 3095）：读取 / 写入 / 重置与键格式校验。"""

from __future__ import annotations

import httpx
import pytest

from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3095)

_API = "/api/v1/preferences"


class TestPreferenceApi(PlatformTenantSessionCase):
    """单键偏好的读写与重置（键按命名空间派生，避免与并行用例撞行）。"""

    def _key(self, suffix: str) -> str:
        """按命名空间派生偏好键（键规范只允许小写字母 / 数字 / 下划线）。

        Args:
            suffix: 业务后缀（并入域名，保证同用例内唯一）。

        Returns:
            str: 偏好键（`{域}.theme`）。
        """
        salt = int(self.ns.prefix[2:], 16) % 1_000_000
        return f"ui.p{salt}_{suffix.replace('-', '_').lower()}"

    async def test_get_returns_key_and_value(self) -> None:
        """读取未设置的键：回带键与默认值。"""
        key = self._key("pref-get")

        response = await self.http.get(f"{_API}/{key}")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["key"] == key
        assert "value" in data

    async def test_put_echoes_value(self) -> None:
        """写入回显提交值（upsert）。"""
        key = self._key("pref-put")

        response = await self.http.put(f"{_API}/{key}", json={"value": {"mode": "dark"}})

        assert response.status_code == 200
        assert response.json()["data"]["value"] == {"mode": "dark"}

    async def test_delete_resets(self) -> None:
        """重置单键：响应成功且无数据。"""
        key = self._key("pref-del")

        response = await self.http.delete(f"{_API}/{key}")

        assert response.status_code == 200
        assert response.json()["code"] == 0

    async def test_rejects_invalid_key(self) -> None:
        """键不符合 `{域}.{键}` 规范（10001）。"""
        for key in ("theme", "ui..theme", ".theme"):
            response = await self.http.get(f"{_API}/{key}")
            assert response.json()["code"] == 10001

    async def test_requires_login(self) -> None:
        """未登录（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
            response = await anonymous.get(f"{_API}/{self._key('pref-anon')}")

        assert response.status_code == 401
