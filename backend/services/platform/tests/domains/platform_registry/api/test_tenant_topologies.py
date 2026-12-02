"""租户部署拓扑管理面端点（Kiwi 3329）：整批替换、版本、导出与七类校验。

口径：
- 作用域是「某租户的某业务域由哪个部署单元承载」；用例一律用**命名空间派生的自造租户**，
  `tenant_id=0`（默认拓扑，全局唯一单版本行）只读不写；
- 整批替换语义：旧版本行软删、新版本行写入、版本递增；失败整体回滚；
- 校验：域已登记 / 单元命名 / 同域唯一 / 非空 / 模板名合法 / 版本递增（默认拓扑另加「覆盖全部域」）。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_tenant_topology

pytestmark = pytest.mark.kiwi_id(3329)

_API = "/api/v1/tenant-topologies"
_DOMAIN = "notification"


class _TopologyCase(PlatformSessionCase):
    """拓扑端点用例构造（自造租户 + 收尾硬删）。"""

    async def setup_layer(self) -> None:
        """前置：派生自造租户与部署单元（绝不写默认拓扑）。"""
        await super().setup_layer()
        self.tenant_id = int(self.ns.prefix[2:], 16)
        self.unit_key = f"u{self.ns.prefix}"

    async def cleanup_layer(self) -> None:
        """后置：硬删自造租户的全部拓扑行。"""
        await drop_tenant_topology(self.session, self.tenant_id)
        await super().cleanup_layer()

    def rows(self, *pairs: tuple[str, str]) -> list[dict[str, str]]:  # bare-collections:allow（httpx 请求体须内置容器）
        """构造整批行（域 → 部署单元）。"""
        return [{"domain_key": domain, "unit_key": unit, "status": "enabled", "note": ""} for domain, unit in pairs]


class TestTopologyWriteApi(_TopologyCase):
    """整批替换。"""

    async def test_replace_creates_version_one(self) -> None:
        """首次写入版本 1，生效行与请求一致。"""
        response = await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["tenant_id"] == str(self.tenant_id)
        assert data["version"] == 1
        assert [row["domain_key"] for row in data["rows"]] == [_DOMAIN]
        assert data["rows"][0]["unit_key"] == self.unit_key

    async def test_replace_increments_version(self) -> None:
        """再次替换版本递增（当前版本 + 1）。"""
        await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        second = await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        assert second.status_code == 200
        assert second.json()["data"]["version"] == 2

    async def test_replace_rejects_version_rollback(self) -> None:
        """显式版本小于等于当前版本 409 + 10003。"""
        await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        response = await self.http.put(
            f"{_API}/{self.tenant_id}",
            json={"rows": self.rows((_DOMAIN, self.unit_key)), "version": 1},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10003

    async def test_replace_with_template(self) -> None:
        """模板展开为全部已登记域（单单元模板）。"""
        response = await self.http.put(f"{_API}/{self.tenant_id}", json={"template": "single"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["version"] == 1
        assert len(data["rows"]) > 1
        assert all(row["status"] == "enabled" for row in data["rows"])

    async def test_replace_rejects_unknown_template(self) -> None:
        """未知模板名 10001。"""
        response = await self.http.put(f"{_API}/{self.tenant_id}", json={"template": f"absent-{self.ns.prefix}"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_rows_and_template_together(self) -> None:
        """`rows` 与 `template` 只能二选一。"""
        response = await self.http.put(
            f"{_API}/{self.tenant_id}",
            json={"rows": self.rows((_DOMAIN, self.unit_key)), "template": "single"},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_neither_rows_nor_template(self) -> None:
        """两者都不给 10001。"""
        response = await self.http.put(f"{_API}/{self.tenant_id}", json={})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_empty_rows(self) -> None:
        """空拓扑 10001（每个部署单元至少要承载一个业务域）。"""
        response = await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": []})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_unknown_domain(self) -> None:
        """未登记业务域 10001。"""
        response = await self.http.put(
            f"{_API}/{self.tenant_id}",
            json={"rows": self.rows((f"absent-{self.ns.prefix}", self.unit_key))},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_illegal_unit(self) -> None:
        """部署单元命名非法（大写）10001。"""
        response = await self.http.put(
            f"{_API}/{self.tenant_id}",
            json={"rows": [{"domain_key": _DOMAIN, "unit_key": "UPPER", "status": "enabled", "note": ""}]},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_replace_rejects_duplicate_domain(self) -> None:
        """同一租户同一业务域只能映射一个单元 409 + 10003。"""
        response = await self.http.put(
            f"{_API}/{self.tenant_id}",
            json={
                "rows": [
                    {"domain_key": _DOMAIN, "unit_key": self.unit_key, "status": "enabled", "note": ""},
                    {"domain_key": _DOMAIN, "unit_key": f"{self.unit_key}-b", "status": "enabled", "note": ""},
                ]
            },
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10003


class TestTopologyReadApi(_TopologyCase):
    """清单与导出。"""

    async def test_list_filters_by_tenant(self) -> None:
        """按租户筛选收敛到自造记录。"""
        await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        response = await self.http.get(_API, params={"tenant_id": self.tenant_id})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] >= 1
        assert all(row["tenant_id"] == str(self.tenant_id) for row in data["list"])

    async def test_export_returns_current_version(self) -> None:
        """按租户导出当前版本行。"""
        await self.http.put(f"{_API}/{self.tenant_id}", json={"rows": self.rows((_DOMAIN, self.unit_key))})

        response = await self.http.get(f"{_API}/{self.tenant_id}")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["version"] == 1
        assert [row["domain_key"] for row in data["rows"]] == [_DOMAIN]

    async def test_export_falls_back_to_default_topology(self) -> None:
        """无记录的租户回退默认拓扑（只读默认行，不写）。"""
        absent = int(self.ns.prefix[2:], 16) + 1

        response = await self.http.get(f"{_API}/{absent}")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["version"] >= 1
        assert data["rows"]

    async def test_export_default_topology(self) -> None:
        """默认拓扑可读（自举后版本 ≥ 1）。"""
        response = await self.http.get(f"{_API}/0")

        assert response.status_code == 200
        assert response.json()["data"]["version"] >= 1
