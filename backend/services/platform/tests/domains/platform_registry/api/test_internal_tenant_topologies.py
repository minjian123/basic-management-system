"""内部拓扑快照端点（Kiwi 3326）：双模鉴权、默认版本与租户专属快照。

口径：
- 服务身份可读全量（拓扑是不含租户业务数据的全局配置）；
- 登录态需 `tenant-topology:query` 权限码，缺失即 403 + 30001；
- 暴露面只回解析必需的三列（`domain_key` / `unit_key` / `status`）+ 租户与版本；
- 用例自造租户拓扑（**绝不写 `tenant_id=0`**），收尾硬删自造行。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.auth import auth_headers
from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_tenant_topology
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3326)

_API = "/api/v1/platform/internal/tenant-topologies"
_TOPOLOGY_API = "/api/v1/tenant-topologies"


class TestInternalTopologySnapshotApi(PlatformSessionCase):
    """拓扑全量快照。"""

    async def setup_layer(self) -> None:
        """前置：派生自造租户与部署单元。"""
        await super().setup_layer()
        self.tenant_id = int(self.ns.prefix[2:], 16)
        self.unit_key = f"u{self.ns.prefix}"

    async def cleanup_layer(self) -> None:
        """后置：硬删自造租户的拓扑行。"""
        await drop_tenant_topology(self.session, self.tenant_id)
        await super().cleanup_layer()

    async def test_snapshot_login_returns_default_version(self) -> None:
        """登录态可读：默认拓扑版本与快照行齐备。"""
        response = await self.http.get(_API)

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["default_version"] >= 1
        assert any(item["tenant_id"] == "0" for item in data["snapshots"])
        default = next(item for item in data["snapshots"] if item["tenant_id"] == "0")
        assert default["rows"]
        assert set(default["rows"][0]) == {"domain_key", "unit_key", "status"}

    async def test_snapshot_service_identity(self) -> None:
        """服务身份可读全量（不要求权限码）。"""
        async with service_client(self.app, "notification") as client:
            response = await client.get(_API)

        assert response.status_code == 200
        assert response.json()["data"]["default_version"] >= 1

    async def test_snapshot_includes_tenant_specific_rows(self) -> None:
        """租户专属拓扑也进快照（默认版本只取 `tenant_id=0` 那一份）。"""
        created = await self.http.put(
            f"{_TOPOLOGY_API}/{self.tenant_id}",
            json={"rows": [{"domain_key": "notification", "unit_key": self.unit_key, "status": "enabled", "note": ""}]},
        )
        assert created.status_code == 200

        response = await self.http.get(_API)

        assert response.status_code == 200
        data = response.json()["data"]
        tenant = next(item for item in data["snapshots"] if item["tenant_id"] == str(self.tenant_id))
        assert [row["domain_key"] for row in tenant["rows"]] == ["notification"]
        assert tenant["version"] == 1

    async def test_snapshot_login_without_permission_forbidden(self) -> None:
        """登录态缺少权限码 403 + 30001（用无任何角色的主体验证）。"""
        transport = httpx.ASGITransport(app=self.app)
        headers = dict(auth_headers(subject=str(int(self.ns.prefix[2:], 16))))
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
            response = await client.get(_API)

        assert response.status_code == 403
        assert response.json()["code"] == 30001
