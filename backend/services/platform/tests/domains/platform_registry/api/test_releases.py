"""发布清单管理面端点（Kiwi 3324）：分页筛选、按单元最近发布与明细。

口径：
- 发布记录**不可变且只读**（写入口在部署编排 `ops.release`）：用例自造发布行 + 明细，
  收尾硬删；
- 部署单元与作用范围按命名空间派生（作用范围用非 0 自造租户，避免与默认拓扑语义混淆）；
- 列表不取明细、单条与「最近发布」取明细。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_release_manifest, seed_release_manifest

pytestmark = pytest.mark.kiwi_id(3324)

_API = "/api/v1/releases"


class _ReleaseCase(PlatformSessionCase):
    """发布端点用例构造（自造发布 + 明细）。"""

    _created: ConcurrentStableList[int]

    async def setup_layer(self) -> None:
        """前置：清空自造行登记与派生键。"""
        await super().setup_layer()
        self._created = ConcurrentStableList()
        self.unit_key = f"u{self.ns.prefix}"
        self.tenant_scope = int(self.ns.prefix[2:], 16)

    async def cleanup_layer(self) -> None:
        """后置：硬删自造发布（明细 + 主表）。"""
        for manifest_id in self._created:
            await drop_release_manifest(self.session, manifest_id)
        await super().cleanup_layer()

    async def create_release(self, *, version: int = 1, status: str = "released") -> int:
        """造一次发布（含两条明细）并登记收尾清理。"""
        domains = (
            ("user", "0.1.0", "0.1.0", "rev-1"),
            ("role", "0.1.0", "0.1.0", None),
        )
        manifest_id = await seed_release_manifest(
            self.session,
            unit_key=self.unit_key,
            tenant_scope=self.tenant_scope,
            version=version,
            status=status,
            note="用例发布",
            domains=domains,
        )
        self._created.add(manifest_id)
        return manifest_id


class TestReleaseListApi(_ReleaseCase):
    """清单（分页 + 三类筛选）。"""

    async def test_list_filters_by_unit(self) -> None:
        """按部署单元筛选收敛到自造发布。"""
        await self.create_release()

        response = await self.http.get(_API, params={"unit_key": self.unit_key})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] >= 1
        assert data["list"][0]["unit_key"] == self.unit_key
        assert data["list"][0]["domains"]

    async def test_list_filters_by_status(self) -> None:
        """状态筛选下每条都是该状态。"""
        await self.create_release(status="failed")

        response = await self.http.get(_API, params={"status": "failed", "size": 5})

        assert response.status_code == 200
        assert all(item["status"] == "failed" for item in response.json()["data"]["list"])

    async def test_list_filters_by_scope(self) -> None:
        """按作用范围筛选（自造租户范围）。"""
        await self.create_release()

        response = await self.http.get(_API, params={"tenant_scope": self.tenant_scope})

        assert response.status_code == 200
        assert all(item["tenant_scope"] == self.tenant_scope for item in response.json()["data"]["list"])


class TestReleaseRecentApi(_ReleaseCase):
    """按单元查最近发布。"""

    async def test_recent_returns_latest_first(self) -> None:
        """最近发布按批次号降序，首条即当前版本，且带逐域明细。"""
        await self.create_release(version=1)
        await self.create_release(version=2)

        response = await self.http.get(
            _API + "/recent",
            params={"unit_key": self.unit_key, "tenant_scope": self.tenant_scope},
        )

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert items[0]["manifest_version"] == 2
        assert {entry["domain_key"] for entry in items[0]["domains"]} == {"user", "role"}

    async def test_recent_limit_bounds(self) -> None:
        """条数上限越界按参数非法拦下（0 / 51）。"""
        params = {"unit_key": self.unit_key, "tenant_scope": self.tenant_scope}
        zero = await self.http.get(_API + "/recent", params={**params, "limit": 0})
        over = await self.http.get(_API + "/recent", params={**params, "limit": 51})

        assert zero.status_code == 200
        assert zero.json()["code"] == 10001
        assert over.status_code == 200
        assert over.json()["code"] == 10001


class TestReleaseDetailApi(_ReleaseCase):
    """按主键取一次发布。"""

    async def test_detail_returns_domains(self) -> None:
        """命中时带逐域明细（空 revision 的域原样回 null）。"""
        manifest_id = await self.create_release()

        response = await self.http.get(f"{_API}/{manifest_id}")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["unit_key"] == self.unit_key
        revisions = {entry["domain_key"]: entry["schema_revision"] for entry in data["domains"]}
        assert revisions == {"user": "rev-1", "role": None}

    async def test_detail_not_found(self) -> None:
        """不存在 404 + 10002。"""
        response = await self.http.get(f"{_API}/9000000000000000002")

        assert response.status_code == 404
        assert response.json()["code"] == 10002
