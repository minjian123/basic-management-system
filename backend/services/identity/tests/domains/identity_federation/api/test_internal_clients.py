"""身份只读能力契约测试（阶段十 02_01；Kiwi 3618）。

覆盖：
- `deploy/registry/identity.toml` 能力声明与 `deploy/contracts/identity.json` 路径定位；
- `POST /api/v1/identity/internal/clients/verify` 能力鉴权（服务 JWT + 域声明 + 能力分配）；
- 校验语义：成功 / 密钥错误 / 停用 / 公共客户端 / 未找到 / 租户隔离，响应不含密钥明文与哈希。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.registry.products import inspect_product_manifests, load_product_manifest
from bms_identity.capabilities import CAPABILITY_IDENTITY_CLIENT_VERIFY
from bms_identity.domains.identity_federation.api.internal_clients import _require_tenant  # pyright: ignore[reportPrivateUsage]
from tests_support.identity import create_client_row, password_hash
from tests_support.service_cases import IdentitySessionCase, ServiceUnitCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3618)

_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_MANIFEST_PATH = _BACKEND_ROOT.parent / "deploy" / "registry" / "identity.toml"
_CONTRACT_PATH = _BACKEND_ROOT.parent / "deploy" / "contracts" / "identity.json"
_VERIFY = "/api/v1/identity/internal/clients/verify"


class TestIdentityManifest(ServiceUnitCase):
    """能力声明与契约路径定位。"""

    async def test_manifest_declares_client_verify_capability(self) -> None:
        """清单声明能力要素、默认消费方 open，且清单校验无错误。"""
        manifest = load_product_manifest(_MANIFEST_PATH)

        assert manifest.product_key == "identity"
        assert len(manifest.collaborations) == 2
        records = {item.name: item for item in manifest.collaborations}
        record = records[CAPABILITY_IDENTITY_CLIENT_VERIFY]
        assert record.name == CAPABILITY_IDENTITY_CLIENT_VERIFY == "identity.identity_federation.client-verify"
        assert record.domain == "identity_federation"
        assert record.kind == "read"
        assert record.path == _VERIFY
        assert record.frontend_prefix == "identity"
        assert record.contract_version == "0.1.0"
        assert list(record.default_consumers) == ["open"]

        inspection = inspect_product_manifests(ConcurrentStableList((_MANIFEST_PATH,)))
        assert list(inspection.errors) == []

    async def test_contract_snapshot_contains_capability_path(self) -> None:
        """identity 公开契约快照包含能力访问面路径。"""
        contract = cast("dict[str, Any]", json.loads(_CONTRACT_PATH.read_text(encoding="utf-8")))
        paths = cast("dict[str, Any]", contract["paths"])

        assert _VERIFY in paths
        assert "/api/v1/open/clients/{client_id}" in paths
        assert "/api/v1/open/clients/{client_id}/revoke-token" in paths


class _CapabilityCase(IdentitySessionCase):
    """能力端点用例共用：造客户端并调用真实系统身份服务。"""

    async def make_client(
        self,
        *,
        suffix: str,
        secret_hash: str | None = None,
        status: str = "enabled",
        ip_whitelist: Any = ("10.0.0.0/8",),
    ) -> Any:
        """按命名空间造客户端行并提交。

        Args:
            suffix: 客户端后缀。
            secret_hash: 密钥哈希（None 为公共客户端）。
            status: 状态。
            ip_whitelist: IP 白名单。

        Returns:
            Any: 已落库的 `SysClient` 行。
        """
        return await create_client_row(
            self.session,
            client_id=self.key(suffix),
            secret_hash=secret_hash,
            ip_whitelist=ip_whitelist,
            status=status,
        )

    async def call_verify(
        self,
        body: Any,
        *,
        identity_service: str = "open",
        domains: Any = ("identity_federation",),
        tenant_id: str = "1001",
    ) -> Any:
        """以服务身份经真实 HTTP 调用能力端点。

        Args:
            body: 请求体。
            identity_service: 调用方服务标识。
            domains: 令牌承载业务域。
            tenant_id: 租户主键请求头。

        Returns:
            Any: HTTP 响应。
        """
        async with service_http(
            "identity",
            identity_service,
            domains=domains,
            tenant_id=tenant_id,
        ) as client:
            return await client.post(_VERIFY, json=body)


class TestCapabilityEndpoint(_CapabilityCase):
    """能力端点鉴权与校验语义。"""

    async def test_verify_success_returns_config_without_secret(self) -> None:
        """合法机密客户端通过校验并返回配置（无密钥明文 / 哈希）。"""
        client = await self.make_client(suffix="ok", secret_hash=password_hash())

        response = await self.call_verify({"client_id": client.client_id, "client_secret": "Passw0rd!Bms831"})

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["found"] is True
        assert data["verified"] is True
        assert data["reason"] == "ok"
        assert data["client_id"] == client.client_id
        assert data["tenant_id"] == "1001"
        assert data["grant_types"] == ["authorization_code"]
        assert data["scopes"] == ["openid", "profile"]
        assert data["ip_whitelist"] == ["10.0.0.0/8"]
        assert data["status"] == "enabled"
        assert int(data["version"]) >= 1
        assert "client_secret" not in data
        assert "client_secret_hash" not in data

    async def test_verify_reason_branches(self) -> None:
        """密钥错误 / 停用 / 公共客户端 / 未找到 返回对应 reason。"""
        confidential = await self.make_client(suffix="wrong", secret_hash=password_hash())
        wrong = await self.call_verify({"client_id": confidential.client_id, "client_secret": "wrong"})
        assert wrong.json()["data"]["found"] is True
        assert wrong.json()["data"]["verified"] is False
        assert wrong.json()["data"]["reason"] == "invalid_credentials"

        disabled = await self.make_client(suffix="dis", secret_hash=password_hash(), status="disabled")
        disabled_response = await self.call_verify(
            {"client_id": disabled.client_id, "client_secret": "Passw0rd!Bms831"}
        )
        disabled_data = disabled_response.json()["data"]
        assert (disabled_data["found"], disabled_data["verified"], disabled_data["reason"]) == (
            True,
            False,
            "disabled",
        )
        assert disabled_data["status"] == "disabled"

        public = await self.make_client(suffix="pub", secret_hash=None)
        public_response = await self.call_verify({"client_id": public.client_id, "client_secret": ""})
        public_data = public_response.json()["data"]
        assert (public_data["found"], public_data["verified"], public_data["reason"]) == (
            True,
            False,
            "public_client",
        )

        absent_response = await self.call_verify({"client_id": "absent-client", "client_secret": "x"})
        absent_data = absent_response.json()["data"]
        assert absent_data == {
            "found": False,
            "verified": False,
            "reason": "not_found",
            "client_id": "absent-client",
            "tenant_id": "1001",
            "grant_types": [],
            "scopes": [],
            "ip_whitelist": [],
            "status": "",
            "version": 0,
        }

    async def test_verify_rejects_user_token_and_unauthorized_service(self) -> None:
        """用户票据 401；未授权消费方 / 未声明业务域 403。"""
        user_response = await self.http.post(_VERIFY, json={"client_id": "x", "client_secret": ""})
        assert user_response.status_code in (401, 403)

        unauthorized = await self.call_verify(
            {"client_id": "x", "client_secret": ""},
            identity_service="identity",
        )
        assert unauthorized.status_code == 403
        assert unauthorized.json()["code"] == 30001

        no_domain = await self.call_verify({"client_id": "x", "client_secret": ""}, domains=())
        assert no_domain.status_code == 403

        wrong_domain = await self.call_verify({"client_id": "x", "client_secret": ""}, domains=("other",))
        assert wrong_domain.status_code == 403

    async def test_verify_tenant_isolation(self) -> None:
        """不同租户看不到别家客户端（按租户库隔离）。"""
        client = await self.make_client(suffix="iso", secret_hash=password_hash())

        other_tenant = await self.call_verify(
            {"client_id": client.client_id, "client_secret": "Passw0rd!Bms831"},
            tenant_id="2002",
        )

        data = other_tenant.json()["data"]
        assert (data["found"], data["verified"], data["reason"], data["tenant_id"]) == (
            False,
            False,
            "not_found",
            "2002",
        )

    async def test_missing_tenant_context_is_unauthorized(self) -> None:
        """缺租户上下文 / 缺租户主键 → 20001 / 401。"""
        from bms_core.db.tenant import TenantContext

        with pytest.raises(Exception) as missing:
            _require_tenant(None)
        self.assert_error(missing.value, code=20001)

        with pytest.raises(Exception) as no_id:
            _require_tenant(TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=None))
        self.assert_error(no_id.value, code=20001)
