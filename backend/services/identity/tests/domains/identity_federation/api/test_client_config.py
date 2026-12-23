"""身份客户端配置只读能力与 open 消费方测试（阶段十 03_01；Kiwi 3624）。

覆盖：
- `deploy/registry/identity.toml` 能力声明（client-verify + client-config 两条，默认消费方 open）与清单校验；
- `deploy/contracts/identity.json` 快照包含 `/api/v1/identity/internal/clients/config` 与
  `ClientConfigRequest` / `ClientConfigResult` schemas；
- 系统 HTTP `POST /api/v1/identity/internal/clients/config`：服务能力鉴权（服务 JWT + 能力分配 + 业务域），
  启用 / 停用 / 未找到返回结构（不含密钥明文与哈希），租户隔离，请求体非法 10001；
- 用户票据 / 未授权消费方 / 错域拒绝。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.registry.products import inspect_product_manifests, load_product_manifest
from bms_identity.capabilities import CAPABILITY_IDENTITY_CLIENT_CONFIG, CAPABILITY_IDENTITY_CLIENT_VERIFY
from tests_support.identity import create_client_row, password_hash
from tests_support.service_cases import IdentitySessionCase, ServiceUnitCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3624)

_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_MANIFEST_PATH = _BACKEND_ROOT.parent / "deploy" / "registry" / "identity.toml"
_CONTRACT_PATH = _BACKEND_ROOT.parent / "deploy" / "contracts" / "identity.json"
_CONFIG = "/api/v1/identity/internal/clients/config"


class TestIdentityConfigManifest(ServiceUnitCase):
    """能力声明与契约路径定位。"""

    async def test_manifest_declares_client_config_capability(self) -> None:
        """清单声明两条能力（client-verify / client-config），默认消费方 open，校验无错误。"""
        manifest = load_product_manifest(_MANIFEST_PATH)

        assert manifest.product_key == "identity"
        assert len(manifest.collaborations) == 2
        records = {record.name: record for record in manifest.collaborations}
        assert set(records) == {CAPABILITY_IDENTITY_CLIENT_VERIFY, CAPABILITY_IDENTITY_CLIENT_CONFIG}
        record = records[CAPABILITY_IDENTITY_CLIENT_CONFIG]
        assert record.name == "identity.identity_federation.client-config"
        assert record.domain == "identity_federation"
        assert record.kind == "read"
        assert record.path == _CONFIG
        assert record.frontend_prefix == "identity"
        assert record.contract_version == "0.1.0"
        assert list(record.default_consumers) == ["open"]

        inspection = inspect_product_manifests(ConcurrentStableList((_MANIFEST_PATH,)))
        assert list(inspection.errors) == []

    async def test_contract_snapshot_contains_config_path_and_schemas(self) -> None:
        """identity 公开契约快照包含配置读取路径与请求 / 响应 schema。"""
        contract = cast("dict[str, Any]", json.loads(_CONTRACT_PATH.read_text(encoding="utf-8")))
        paths = cast("dict[str, Any]", contract["paths"])
        schemas = cast("dict[str, Any]", cast("dict[str, Any]", contract["components"])["schemas"])

        assert _CONFIG in paths
        assert "ClientConfigRequest" in schemas
        assert "ClientConfigResult" in schemas
        assert "ApiResponse_ClientConfigResult_" in schemas


class _ConfigCase(IdentitySessionCase):
    """能力端点用例共用：造客户端并以服务身份调用真实身份服务。"""

    async def make_client(
        self,
        *,
        suffix: str,
        status: str = "enabled",
    ) -> Any:
        """按命名空间造客户端行并提交。

        Args:
            suffix: 客户端后缀。
            status: 状态。

        Returns:
            Any: 已落库的 `SysClient` 行。
        """
        return await create_client_row(
            self.session,
            client_id=self.key(suffix),
            secret_hash=password_hash(),
            grant_types=("client_credentials",),
            scopes=("open:read", "open:write"),
            ip_whitelist=("10.0.0.0/8",),
            status=status,
        )

    async def call_config(
        self,
        body: Any,
        *,
        identity_service: str = "open",
        domains: Any = ("identity_federation",),
        tenant_id: str = "1001",
    ) -> Any:
        """以服务身份经真实 HTTP 调用配置能力端点。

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
            return await client.post(_CONFIG, json=body)


class TestClientConfigEndpoint(_ConfigCase):
    """配置能力端点鉴权与返回结构。"""

    async def test_enabled_client_returns_config_without_secret(self) -> None:
        """启用客户端返回完整配置（不含密钥明文 / 哈希）。"""
        client = await self.make_client(suffix="ok")

        response = await self.call_config({"client_id": client.client_id})

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["found"] is True
        assert data["client_id"] == client.client_id
        assert data["tenant_id"] == "1001"
        assert data["grant_types"] == ["client_credentials"]
        assert data["scopes"] == ["open:read", "open:write"]
        assert data["ip_whitelist"] == ["10.0.0.0/8"]
        assert data["status"] == "enabled"
        assert int(data["version"]) >= 1
        assert "client_secret" not in data
        assert "client_secret_hash" not in data

    async def test_disabled_client_returns_disabled_config(self) -> None:
        """停用客户端仍返回配置与 status=disabled（由调用方决定拒绝）。"""
        client = await self.make_client(suffix="dis", status="disabled")

        response = await self.call_config({"client_id": client.client_id})

        data = response.json()["data"]
        assert data["found"] is True
        assert data["status"] == "disabled"
        assert data["scopes"] == ["open:read", "open:write"]
        assert data["ip_whitelist"] == ["10.0.0.0/8"]

    async def test_absent_client_returns_defaults(self) -> None:
        """未找到客户端：found=false 与默认空值，回显 client_id / tenant_id。"""
        response = await self.call_config({"client_id": "absent-client"})

        assert response.status_code == 200
        assert response.json()["code"] == 0
        assert response.json()["data"] == {
            "found": False,
            "client_id": "absent-client",
            "tenant_id": "1001",
            "grant_types": [],
            "scopes": [],
            "ip_whitelist": [],
            "status": "",
            "version": 0,
        }

    async def test_tenant_isolation(self) -> None:
        """不同租户看不到别家客户端配置（按租户库隔离）。"""
        client = await self.make_client(suffix="iso")

        other = await self.call_config({"client_id": client.client_id}, tenant_id="2002")

        data = other.json()["data"]
        assert (data["found"], data["client_id"], data["tenant_id"]) == (False, client.client_id, "2002")

    async def test_invalid_request_body_returns_param_error(self) -> None:
        """缺少 client_id / 空串 → 10001 参数错误。"""
        missing = await self.call_config({})
        empty = await self.call_config({"client_id": ""})

        assert missing.json()["code"] == 10001
        assert empty.json()["code"] == 10001

    async def test_rejects_user_token_and_unauthorized_service(self) -> None:
        """用户票据 401/403；未授权消费方 / 无域 / 错域 403。"""
        user_response = await self.http.post(_CONFIG, json={"client_id": "x"})
        assert user_response.status_code in (401, 403)

        unauthorized = await self.call_config({"client_id": "x"}, identity_service="identity")
        assert unauthorized.status_code == 403
        assert unauthorized.json()["code"] == 30001

        no_domain = await self.call_config({"client_id": "x"}, domains=())
        assert no_domain.status_code == 403

        wrong_domain = await self.call_config({"client_id": "x"}, domains=("other",))
        assert wrong_domain.status_code == 403
