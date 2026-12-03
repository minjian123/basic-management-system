"""租户内部服务端点（Kiwi 3389）：模块状态与配额四端点。

这四个端点是**服务间契约**（platform 建用户、file 上传都要先问配额）：鉴权必须是服务令牌（用户票据
与匿名一律拒），无配额行要放行（平台租户与未配置租户），超限统一 82005。
"""

from __future__ import annotations

import httpx
import pytest

from bms_core.models.tenant.tenant_module import TENANT_MODULE_DISABLED, TENANT_MODULE_ENABLED
from bms_core.models.tenant.tenant_quota import QUOTA_KEY_STORAGE_BYTES, QUOTA_KEY_USER_COUNT
from tests_support.service_cases import TenantCase, TenantSessionCase
from tests_support.service_token import service_client
from tests_support.tenant import seed_tenant, seed_tenant_module, seed_tenant_quota

pytestmark = pytest.mark.kiwi_id(3389)

_STATUS = "/api/v1/tenant/internal/modules/status"
_CHECK = "/api/v1/tenant/internal/quotas/check"
_CONSUME = "/api/v1/tenant/internal/quotas/consume"
_RELEASE = "/api/v1/tenant/internal/quotas/release"


class _InternalCase(TenantSessionCase):
    """内部端点用例共用：本用例租户。"""

    tenant_id: int

    async def setup_layer(self) -> None:
        """造一条本用例租户并提交（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        row = await seed_tenant(self.session, code=self.ns.code("int"))
        await self.session.commit()
        self.tenant_id = int(row.id)


class TestAuth(TenantCase):
    """鉴权：匿名与用户票据都不得调用服务间端点。"""

    async def test_anonymous_rejected(self) -> None:
        """匿名请求 401。"""
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        try:
            response = await client.get(_STATUS, params={"tenant_id": 1})
        finally:
            await client.aclose()

        assert response.status_code == 401

    async def test_user_token_rejected(self) -> None:
        """用户 access 令牌不是服务令牌，一律拒。"""
        response = await self.http.get(_STATUS, params={"tenant_id": 1})

        assert response.status_code in (401, 403)


class TestModuleStatus(_InternalCase):
    """模块状态集（模块门禁回源）。"""

    async def test_returns_enabled_and_disabled(self) -> None:
        """按清单区分启用与停用两组，版本号等于行数。"""
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key="pur", status=TENANT_MODULE_ENABLED)
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key="pay", status=TENANT_MODULE_DISABLED)
        await self.session.commit()

        async with service_client(self.app, "platform") as client:
            response = await client.get(_STATUS, params={"tenant_id": self.tenant_id})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["enabled"] == ["pur"]
        assert data["disabled"] == ["pay"]
        assert data["version"] == 2

    async def test_unknown_tenant_returns_empty(self) -> None:
        """未开通任何模块的租户返回空清单（不是 404）。"""
        async with service_client(self.app, "platform") as client:
            response = await client.get(_STATUS, params={"tenant_id": self.tenant_id + 1})

        assert response.status_code == 200
        assert response.json()["data"]["enabled"] == []


class TestQuotaCheck(_InternalCase):
    """配额校验（不写）。"""

    async def test_allows_without_quota_row(self) -> None:
        """无配额行视为不限制：放行、限额为空。"""
        async with service_client(self.app, "platform") as client:
            response = await client.post(
                _CHECK,
                json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_USER_COUNT, "amount": 5},
            )

        assert response.status_code == 200
        assert response.json()["data"] == {"allowed": True, "used_value": 0, "limit_value": None}

    async def test_rejects_when_exceeded(self) -> None:
        """超限返回 82005（HTTP 409），且不改用量。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=2, used_value=2
        )
        await self.session.commit()

        async with service_client(self.app, "platform") as client:
            response = await client.post(
                _CHECK,
                json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_USER_COUNT, "amount": 1},
            )

        self.assert_error(response, code=82005, status=409)

    async def test_rejects_non_positive_amount(self) -> None:
        """占用数量须为正（0 被请求契约拦下；统一错误处理器以业务码表达）。"""
        async with service_client(self.app, "platform") as client:
            response = await client.post(
                _CHECK, json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_USER_COUNT, "amount": 0}
            )

        body = response.json()
        assert response.status_code != 200 or body.get("code") != 0
        assert body.get("code") == 10001

    async def test_requires_service_token(self) -> None:
        """无服务令牌即拒（模块级 `require_service`）。"""
        response = await self.http.post(
            _CHECK,
            json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_USER_COUNT, "amount": 1},
            headers={"Authorization": ""},
        )

        assert response.status_code == 401


class TestQuotaConsumeRelease(_InternalCase):
    """配额占用与释放（写入）。"""

    async def test_consume_increments_then_release_decrements(self) -> None:
        """占用后用量 +2，释放后回落到 0。"""
        await seed_tenant_quota(self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_STORAGE_BYTES, limit_value=100)
        await self.session.commit()

        async with service_client(self.app, "file") as client:
            consumed = await client.post(
                _CONSUME,
                json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_STORAGE_BYTES, "amount": 2},
            )
            released = await client.post(
                _RELEASE,
                json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_STORAGE_BYTES, "amount": 2},
            )

        assert consumed.status_code == 200
        assert consumed.json()["data"]["used_value"] == 2
        assert released.status_code == 200
        assert released.json()["data"]["used_value"] == 0

    async def test_consume_over_limit_returns_82005(self) -> None:
        """原子占用超限即 82005。"""
        await seed_tenant_quota(
            self.session, mid=self.tenant_id, quota_key=QUOTA_KEY_STORAGE_BYTES, limit_value=1, used_value=1
        )
        await self.session.commit()

        async with service_client(self.app, "file") as client:
            response = await client.post(
                _CONSUME,
                json={"tenant_id": str(self.tenant_id), "quota_key": QUOTA_KEY_STORAGE_BYTES, "amount": 1},
            )

        self.assert_error(response, code=82005, status=409)


class TestDataScoping(_InternalCase):
    """端点按 `mid` 过滤：别的租户的模块清单不会串到本租户。"""

    async def test_status_is_scoped_per_tenant(self) -> None:
        """两个租户各开通不同模块，状态集互不影响。"""
        other = await seed_tenant(self.session, code=self.ns.code("other"))
        await seed_tenant_module(self.session, mid=self.tenant_id, module_key="pur", status=TENANT_MODULE_ENABLED)
        await seed_tenant_module(self.session, mid=int(other.id), module_key="pay", status=TENANT_MODULE_ENABLED)
        await self.session.commit()

        async with service_client(self.app, "platform") as client:
            mine = await client.get(_STATUS, params={"tenant_id": self.tenant_id})
            theirs = await client.get(_STATUS, params={"tenant_id": int(other.id)})

        assert mine.json()["data"]["enabled"] == ["pur"]
        assert theirs.json()["data"]["enabled"] == ["pay"]
