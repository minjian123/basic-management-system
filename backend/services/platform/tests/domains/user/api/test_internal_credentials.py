"""内部凭据端点（Kiwi 3092）：口令校验 / 改密 / 登录态写回三端点。"""

from __future__ import annotations

import pytest

from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from tests_support.cases import PlatformTenantSessionCase
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3092)

_API = "/api/v1/platform/internal/credentials"
_PASSWORD = "Passw0rd!"


class TestInternalCredentialApi(PlatformTenantSessionCase):
    """服务间凭据端点（identity 专属）。"""

    async def _user_with_password(self, suffix: str) -> tuple[int, str]:
        """造一个口令已知的用户。

        Args:
            suffix: 命名空间内业务后缀。

        Returns:
            tuple[int, str]: 用户主键与登录账号。
        """
        hasher = Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)
        user = await self.create_user(suffix=suffix, password_hash=hasher.hash(_PASSWORD))
        return int(user.id), user.username

    async def test_verify_valid_and_invalid(self) -> None:
        """口令正确 valid=True；错误 valid=False 且账号仍存在。"""
        _, username = await self._user_with_password("int-cred")

        async with service_client(self.app, "identity") as client:
            ok = await client.post(f"{_API}/verify", json={"account": username, "password": _PASSWORD})
            bad = await client.post(f"{_API}/verify", json={"account": username, "password": "wrong"})

        assert ok.json()["data"]["found"] is True
        assert ok.json()["data"]["valid"] is True
        assert bad.json()["data"]["valid"] is False

    async def test_verify_absent_account(self) -> None:
        """账号不存在 found=False。"""
        async with service_client(self.app, "identity") as client:
            response = await client.post(
                f"{_API}/verify", json={"account": self.ns.code("int-absent"), "password": _PASSWORD}
            )

        assert response.json()["data"]["found"] is False

    async def test_update_password(self) -> None:
        """改密成功：返回 updated=True 且新口令可校验。"""
        _, username = await self._user_with_password("int-update")

        async with service_client(self.app, "identity") as client:
            updated = await client.post(
                f"{_API}/update-password", json={"account": username, "new_password": "NewPassw0rd!"}
            )
            verified = await client.post(f"{_API}/verify", json={"account": username, "password": "NewPassw0rd!"})

        assert updated.json()["data"]["updated"] is True
        assert verified.json()["data"]["valid"] is True

    async def test_update_password_absent_account(self) -> None:
        """账号不存在 reason=not_found。"""
        async with service_client(self.app, "identity") as client:
            response = await client.post(
                f"{_API}/update-password",
                json={"account": self.ns.code("int-update-absent"), "new_password": "NewPassw0rd!"},
            )

        assert response.json()["data"]["updated"] is False
        assert response.json()["data"]["reason"] == "not_found"

    async def test_login_state_success_and_failure(self) -> None:
        """登录态写回：成功清零、失败累计。"""
        _, username = await self._user_with_password("int-login")

        async with service_client(self.app, "identity") as client:
            failed = await client.post(
                f"{_API}/login-state", json={"account": username, "success": False, "failed_count": 2}
            )
            succeeded = await client.post(f"{_API}/login-state", json={"account": username, "success": True})

        assert failed.json()["data"]["failed_count"] == 2
        assert succeeded.json()["data"]["failed_count"] == 0
        assert succeeded.json()["data"]["last_login_at"] is not None

    async def test_rejects_user_token(self) -> None:
        """用户票据不得访问内部端点（401 / 403）。"""
        response = await self.http.post(f"{_API}/verify", json={"account": "x", "password": "y"})

        assert response.status_code in (401, 403)
