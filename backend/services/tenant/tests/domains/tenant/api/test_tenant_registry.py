"""租户注册只读端点（Kiwi 3387）：三选一取快照、启用清单与唯一启用兜底。

这是全站租户解析的**回源契约**（缓存未命中就来这里）：未知租户必须 404、停用必须 403（不能把停用
当不存在，运维要能区分）、多启用必须 409（不得替你猜一个）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import MultipleActiveTenantsError, TenantNotFoundError
from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE, TENANT_STATUS_SUSPENDED
from bms_tenant.domains.tenant.api import tenant_registry as registry_api
from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
from tests_support.service_cases import TenantSessionCase
from tests_support.tenant import seed_tenant

pytestmark = pytest.mark.kiwi_id(3387)

_PATH = "/api/v1/tenant-registry"


class _RegistryCase(TenantSessionCase):
    """注册端点用例共用：造租户与取快照。"""

    async def seed(self, suffix: str, **kwargs: object) -> int:
        """按命名空间造一条租户并提交。

        Args:
            suffix: 业务后缀。
            **kwargs: 透传 `seed_tenant` 的其他字段。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(self.session, code=self.ns.code(suffix), **kwargs)  # type: ignore[arg-type]
        await self.session.commit()
        return int(row.id)


class TestSnapshot(_RegistryCase):
    """按编码 / 域名 / 主键取快照。"""

    async def test_by_code_returns_snapshot(self) -> None:
        """快照带回编码 / 名称 / 域名 / 状态 / 主键 / 库名基。"""
        domain = f"{self.ns.code('snap')}.example.com"
        tenant_id = await self.seed("snap", domain=domain, db_basis=self.ns.code("basis"))

        response = await self.http.get(_PATH, params={"code": self.ns.code("snap")})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["code"] == self.ns.code("snap")
        assert data["domain"] == domain
        assert data["status"] == TENANT_STATUS_ACTIVE
        assert data["tenant_id"] == str(tenant_id)
        assert data["db_basis"] == self.ns.code("basis")

    async def test_by_domain_and_tenant_id(self) -> None:
        """域名与主键两条来源同样命中。"""
        domain = f"{self.ns.code('alt')}.example.com"
        tenant_id = await self.seed("alt", domain=domain)

        by_domain = await self.http.get(_PATH, params={"domain": domain})
        by_id = await self.http.get(_PATH, params={"tenant_id": str(tenant_id)})

        assert by_domain.status_code == 200
        assert by_id.json()["data"]["code"] == self.ns.code("alt")

    async def test_missing_basis_falls_back_to_code(self) -> None:
        """没有对照行时 `db_basis` 回落当前编码（过渡容错）。"""
        await self.seed("nobasis")

        response = await self.http.get(_PATH, params={"code": self.ns.code("nobasis")})

        assert response.json()["data"]["db_basis"] == self.ns.code("nobasis")

    @pytest.mark.parametrize("params", [{}, {"code": "a", "domain": "b"}, {"tenant_id": "abc"}])
    async def test_rejects_bad_source(self, params: Any) -> None:
        """未给来源 / 给了多个 / 主键非数字一律 10001。"""
        response = await self.http.get(_PATH, params=params)

        self.assert_error(response, code=10001)

    async def test_unknown_tenant_is_404(self) -> None:
        """未知租户 404 / 80001。"""
        response = await self.http.get(_PATH, params={"code": self.ns.code("ghost")})

        self.assert_error(response, code=80001, status=404)

    async def test_suspended_tenant_is_403(self) -> None:
        """停用租户 403 / 80002（与「不存在」区分开）。"""
        await self.seed("stop", status=TENANT_STATUS_SUSPENDED)

        response = await self.http.get(_PATH, params={"code": self.ns.code("stop")})

        self.assert_error(response, code=80002, status=403)


class TestActiveList(_RegistryCase):
    """全部启用租户清单（含平台租户，供消费组 / 作业中心枚举）。"""

    async def test_lists_own_active_tenant(self) -> None:
        """自己的启用租户出现在清单里。"""
        await self.seed("act")

        response = await self.http.get(f"{_PATH}/active")

        codes = [item["code"] for item in response.json()["data"]["items"]]
        assert self.ns.code("act") in codes


class TestSingleActive(_RegistryCase):
    """唯一启用兜底：0 个 / 1 个 / 多个。

    共享库上恒有多个启用租户（全局口径不可真写），故按「状态方法替换」把仓储的 `active_rows`
    换成本用例自造行的清单，其余取数（库名基 / 快照映射）仍走真库。
    """

    def patch_rows(self, monkeypatch: pytest.MonkeyPatch, rows: ConcurrentStableList[object]) -> None:
        """替换 `active_rows` 的返回。

        Args:
            monkeypatch: 补丁工具。
            rows: 期望返回的注册行。
        """

        async def _rows(_self: TenantRegistryRepository, limit: int = 2) -> ConcurrentStableList[object]:
            return rows

        monkeypatch.setattr(TenantRegistryRepository, "active_rows", _rows)

    async def row_of(self, tenant_id: int) -> object:
        """按主键取注册行。

        Args:
            tenant_id: 租户主键。

        Returns:
            object: 注册行。
        """
        row = await TenantRegistryRepository(self.session).by_id(tenant_id)
        assert row is not None
        return row

    async def test_zero_active_is_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """无启用租户即 404 / 80001。"""
        self.patch_rows(monkeypatch, ConcurrentStableList())

        with pytest.raises(TenantNotFoundError) as excinfo:
            await registry_api.get_single_active_tenant(session=self.session)

        self.assert_error(excinfo.value, code=80001)
        assert excinfo.value.http_status == 404

    async def test_single_active_returns_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """恰一个启用租户即返回其快照。"""
        tenant_id = await self.seed("only", db_basis=self.ns.code("only"))
        self.patch_rows(monkeypatch, ConcurrentStableList([await self.row_of(tenant_id)]))

        response = await registry_api.get_single_active_tenant(session=self.session)

        assert str(cast("Any", response.data)["tenant_id"]) == str(tenant_id)

    async def test_single_active_without_basis_falls_back_to_code(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺库名对照行时快照的 `db_basis` 回落当前编码（并记告警）。"""
        tenant_id = await self.seed("only2")
        self.patch_rows(monkeypatch, ConcurrentStableList([await self.row_of(tenant_id)]))

        response = await registry_api.get_single_active_tenant(session=self.session)

        assert cast("Any", response.data)["db_basis"] == self.ns.code("only2")

    async def test_multiple_active_is_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """多个启用租户即 409 / 80004。"""
        first = await self.seed("m1")
        second = await self.seed("m2")
        self.patch_rows(monkeypatch, ConcurrentStableList([await self.row_of(first), await self.row_of(second)]))

        with pytest.raises(MultipleActiveTenantsError) as excinfo:
            await registry_api.get_single_active_tenant(session=self.session)

        self.assert_error(excinfo.value, code=80004)
        assert excinfo.value.http_status == 409
